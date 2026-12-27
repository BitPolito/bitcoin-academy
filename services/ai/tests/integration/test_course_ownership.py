"""Course ownership (issue #211): the owner or a reviewer can rename and delete a course."""
from unittest.mock import patch

import pytest

from app.core.config import create_access_token
from app.db.models import Course, UserRole
from tests.conftest import make_course_with_lessons, make_user

pytestmark = pytest.mark.integration


def _auth(user) -> dict:
    return {"Authorization": f"Bearer {create_access_token(user.id, user.email, user.role)}"}


def _create(client, user) -> dict:
    resp = client.post("/api/courses", json={"title": "Mine"}, headers=_auth(user))
    assert resp.status_code == 201
    return resp.json()


def _rename(client, course_id, user):
    return client.patch(f"/api/courses/{course_id}", json={"title": "New"}, headers=_auth(user))


def _delete(client, course_id, user):
    with patch("app.services.document_service._qvac_delete_workspace_chunks"):
        return client.delete(f"/api/courses/{course_id}", headers=_auth(user))


def test_student_owner_can_rename_and_delete(client, db):
    student = make_user(db, role=UserRole.STUDENT)
    course = _create(client, student)
    assert course["owner_id"] == student.id

    assert _rename(client, course["id"], student).json()["title"] == "New"
    assert _delete(client, course["id"], student).status_code == 200


def test_another_student_is_refused_and_nothing_changes(client, db):
    owner = make_user(db, role=UserRole.STUDENT)
    other = make_user(db, role=UserRole.STUDENT)
    course = _create(client, owner)

    assert _rename(client, course["id"], other).status_code == 403
    assert _delete(client, course["id"], other).status_code == 403
    stored = db.query(Course).filter(Course.id == course["id"]).one()
    assert (stored.title, stored.is_active) == ("Mine", True)


@pytest.mark.parametrize("role", [UserRole.INSTRUCTOR, UserRole.ADMIN])
def test_reviewer_can_manage_any_course(client, db, role):
    owner = make_user(db, role=UserRole.STUDENT)
    reviewer = make_user(db, role=role)
    course = _create(client, owner)

    assert _rename(client, course["id"], reviewer).status_code == 200
    assert _delete(client, course["id"], reviewer).status_code == 200


def test_course_without_owner_stays_reviewer_only(client, db):
    student = make_user(db, role=UserRole.STUDENT)
    course, _ = make_course_with_lessons(db)
    assert course.owner_id is None

    assert _rename(client, course.id, student).status_code == 403
    assert _delete(client, course.id, student).status_code == 403
