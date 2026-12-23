"""How a student enrols in a course, and what who manages it can do about it."""
import pytest
from sqlalchemy.exc import IntegrityError

from app.core.config import create_access_token
from app.core.rate_limit import limiter
from app.db.models import Course, Enrolment, User, UserRole
from app.repositories import enrolment_repo
from tests.conftest import enrol, make_course_with_lessons, make_user


@pytest.fixture
def owner(db) -> User:
    return make_user(db)


@pytest.fixture
def course(db, owner) -> Course:
    row, _ = make_course_with_lessons(db, n_lessons=1)
    row.owner_id = owner.id
    db.commit()
    return row


@pytest.fixture
def call(client):
    """Send a request as a user."""

    def _call(method: str, path: str, user: User, **kwargs):
        role = getattr(user.role, "value", user.role)
        token = create_access_token(user.id, user.email, role)
        return client.request(
            method, f"/api{path}", headers={"Authorization": f"Bearer {token}"}, **kwargs
        )

    return _call


@pytest.fixture
def set_access(call, course, owner):
    def _set(access: str) -> dict:
        response = call("PATCH", f"/courses/{course.id}/enrolment", owner, json={"access": access})
        assert response.status_code == 200
        return response.json()

    return _set


def _listed(call, user: User) -> list[dict]:
    return call("GET", "/courses", user).json()["items"]


def test_a_new_course_is_private(call, db, owner):
    created = call("POST", "/courses", owner, json={"title": "New"}).json()

    settings = call("GET", f"/courses/{created['id']}/enrolment", owner).json()

    assert settings == {"access": "private", "join_code": None, "students": []}
    student = make_user(db)
    assert _listed(call, student) == []
    assert call("POST", f"/courses/{created['id']}/enrol", student).status_code == 404


@pytest.mark.parametrize("role", [UserRole.INSTRUCTOR, UserRole.ADMIN])
def test_instructors_and_admins_can_change_the_setting(call, db, course, role):
    path = f"/courses/{course.id}/enrolment"
    changed = call("PATCH", path, make_user(db, role), json={"access": "open"})
    assert changed.json()["access"] == "open"


def test_an_unknown_setting_is_refused(call, course, owner):
    path = f"/courses/{course.id}/enrolment"
    assert call("PATCH", path, owner, json={"access": "public"}).status_code == 422


def test_the_link_names_the_course_and_enrols_after_a_confirmation(call, db, course, set_access):
    code = set_access("link")["join_code"]
    student = make_user(db)

    invitation = call("GET", f"/join/{code}", student).json()

    assert invitation["title"] == course.title
    assert invitation["can_read"] is False
    assert call("GET", f"/courses/{course.id}", student).status_code == 404
    assert _listed(call, student) == []

    assert call("POST", f"/join/{code}", student).json()["id"] == course.id
    assert call("GET", f"/courses/{course.id}", student).status_code == 200
    assert call("GET", f"/join/{code}", student).json()["can_read"] is True


def test_the_id_of_a_course_with_a_link_is_not_enough_to_enrol(call, db, course, set_access):
    set_access("link")
    assert call("POST", f"/courses/{course.id}/enrol", make_user(db)).status_code == 404
    assert db.query(Enrolment).count() == 0


def test_a_link_that_does_not_work_always_gets_the_same_answer(
    call, db, course, owner, set_access
):
    old = set_access("link")["join_code"]
    new = call("POST", f"/courses/{course.id}/enrolment/link", owner).json()["join_code"]
    student = make_user(db)

    def answers(code: str) -> list[tuple[int, str]]:
        sent = [call(method, f"/join/{code}", student) for method in ("GET", "POST")]
        return [(r.status_code, r.json()["error"]["message"]) for r in sent]

    unknown = answers("unknown")
    assert {status for status, _ in unknown} == {404}
    assert answers(old) == unknown
    assert call("GET", f"/join/{new}", student).status_code == 200

    set_access("private")
    assert answers(new) == unknown
    assert db.query(Enrolment).count() == 0


def test_the_link_of_a_deleted_course_does_not_work(call, db, course, owner, set_access):
    code = set_access("link")["join_code"]
    assert call("DELETE", f"/courses/{course.id}", owner).status_code == 200
    assert call("GET", f"/join/{code}", make_user(db)).status_code == 404


def test_everybody_sees_an_open_course_but_reads_it_only_after_enrolling(
    call, db, course, set_access
):
    set_access("open")
    student = make_user(db)

    [listed] = _listed(call, student)
    assert listed["id"] == course.id
    assert listed["can_read"] is False
    assert listed["owner_id"] is None
    assert call("GET", f"/courses/{course.id}", student).status_code == 404

    assert call("POST", f"/courses/{course.id}/enrol", student).status_code == 200
    assert _listed(call, student)[0]["can_read"] is True
    assert call("GET", f"/courses/{course.id}", student).status_code == 200


def test_changing_the_setting_or_the_link_keeps_the_enrolled_students(
    call, db, course, owner, set_access
):
    code = set_access("link")["join_code"]
    student = make_user(db)
    call("POST", f"/join/{code}", student)

    call("POST", f"/courses/{course.id}/enrolment/link", owner)
    [enrolled] = set_access("private")["students"]

    assert (enrolled["user_id"], enrolled["email"]) == (student.id, student.email)
    assert call("GET", f"/courses/{course.id}", student).status_code == 200


def test_the_link_is_sent_only_to_who_manages_the_course(call, db, course, set_access):
    code = set_access("link")["join_code"]
    student = make_user(db)
    enrol(db, student, course)

    assert call("GET", f"/courses/{course.id}/enrolment", student).status_code == 403
    for path in (f"/courses/{course.id}", "/courses", f"/join/{code}"):
        response = call("GET", path, student)
        assert response.status_code == 200
        assert code not in response.text


def test_a_removed_student_cannot_read_the_course(call, db, course, owner):
    student, other = make_user(db), make_user(db)
    enrol(db, student, course)
    enrol(db, other, course)
    path = f"/courses/{course.id}/enrolment/students/{student.id}"

    left = call("DELETE", path, owner).json()["students"]

    assert [s["user_id"] for s in left] == [other.id]
    assert call("GET", f"/courses/{course.id}", student).status_code == 404
    assert call("GET", f"/courses/{course.id}", other).status_code == 200
    assert call("DELETE", path, owner).status_code == 404


def test_enrolling_twice_changes_nothing_and_an_owner_is_not_a_student(
    call, db, course, owner, set_access
):
    code = set_access("open")["join_code"] or set_access("link")["join_code"]
    student = make_user(db)

    for user in (student, student, owner):
        assert call("POST", f"/join/{code}", user).status_code == 200

    assert [e.user_id for e in db.query(Enrolment)] == [student.id]


def test_two_requests_at_once_enrol_a_student_once(db, course, monkeypatch):
    """The second request looks before the first has saved, then finds the row."""
    student = make_user(db)
    enrol(db, student, course)
    course_id, student_id = course.id, student.id
    db.expunge_all()
    found = db.get
    looks = iter([lambda *_: None])
    monkeypatch.setattr(db, "get", lambda *args: next(looks, found)(*args))

    enrolment_repo.add_student(db, course_id, student_id)

    assert db.query(Enrolment).count() == 1


@pytest.mark.usefixtures("enforce_foreign_keys")
def test_a_student_who_does_not_exist_is_not_enrolled_silently(db, course):
    with pytest.raises(IntegrityError):
        enrolment_repo.add_student(db, course.id, "nobody")


def test_a_link_stops_working_for_good_when_the_course_becomes_private(set_access):
    old = set_access("link")["join_code"]
    assert set_access("private")["join_code"] is None
    assert set_access("link")["join_code"] not in (None, old)


def test_guessing_links_is_limited(call, db):
    student = make_user(db)
    limiter.reset()
    try:
        answers = [
            call(method, f"/join/guess-{i}", student).status_code
            for i, method in enumerate(["GET", "POST"] * 10 + ["GET"])
        ]
    finally:
        limiter.reset()
    assert answers == [404] * 20 + [429]
