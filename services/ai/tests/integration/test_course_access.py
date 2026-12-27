"""Only the owner, instructors, admins and enrolled students can read a course.

The endpoints come from the live OpenAPI schema, debug ones included, and their requests are
built from it. A new endpoint that takes the id of a course or of something inside it is
tested as soon as it exists.
"""
import re
import uuid
from contextlib import contextmanager

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.debug_api import router as debug_router
from app.core.config import create_access_token
from app.db.models import (
    Certificate,
    ChapterTest,
    Course,
    CourseDocument,
    Enrolment,
    GenerationRun,
    Quiz,
    QuizAttempt,
    StudySession,
    User,
    UserRole,
)
from app.db.session import get_db
from app.main import app
from tests.conftest import enrol, make_course_with_lessons, make_user

# Ids that lead to a course, wherever a request carries them.
COURSE_IDS = {"course_id", "document_id", "chapter_id", "lesson_id", "quiz_id", "run_id"}
# Other names for them.
ALIASES = {
    "doc_ids": "document_id",
    "id": "chapter_id",  # in the body of an outline, a chapter or a lesson
    "lesson_ids": "lesson_id",
    "ordered_ids": "chapter_id",
    "target_chapter_id": "chapter_id",
}
# Ids that do not. A new name must go in one of these three groups.
# doc_id and chunk_id are in the citations of an imported turn: stored as text, never looked up.
OTHER_IDS = {"certificate_id", "chunk_id", "doc_id", "session_id", "turn_id", "user_id"}
# They only return what the caller did, so they answer everybody.
OWN_HISTORY = {("GET", "/api/users/me/quiz-attempts")}

_UUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_TIME = re.compile(r"\d{4}-\d\d-\d\d[T ][\d:.+]+")


def _full_app() -> FastAPI:
    """The application with the debug endpoints, which it only has when DEBUG_MODE is on."""
    full = FastAPI()
    full.include_router(app.router)
    full.include_router(debug_router)
    full.exception_handlers.update(app.exception_handlers)
    full.state = app.state
    return full


FULL_APP = _full_app()
SPEC = FULL_APP.openapi()


def _resolve(schema: dict) -> dict:
    """Follow a reference, and take the first type of an optional field."""
    while "$ref" in schema or "anyOf" in schema:
        if "$ref" in schema:
            schema = SPEC["components"]["schemas"][schema["$ref"].rsplit("/", 1)[1]]
        else:
            schema = schema["anyOf"][0]
    return schema


def _parameters(operation: dict, place: str) -> dict[str, dict]:
    return {p["name"]: p for p in operation.get("parameters", []) if p["in"] == place}


def _body_fields(operation: dict) -> tuple[dict[str, dict], list[str]]:
    content = operation.get("requestBody", {}).get("content", {})
    schema = _resolve(content.get("application/json", {}).get("schema", {}))
    return schema.get("properties", {}), schema.get("required", [])


def _field_names(schema: dict, seen: frozenset[str] = frozenset()) -> set[str]:
    """The fields of a body, also inside its objects and lists."""
    if "$ref" in schema:
        if schema["$ref"] in seen:
            return set()
        return _field_names(_resolve(schema), seen | {schema["$ref"]})
    names = set(schema.get("properties", {}))
    parts = [*schema.get("properties", {}).values(), schema.get("items"),
             schema.get("additionalProperties"),
             *(part for key in ("anyOf", "oneOf", "allOf") for part in schema.get(key, []))]
    return names.union(*(_field_names(part, seen) for part in parts if isinstance(part, dict)))


def _id_names(operation: dict) -> set[str]:
    names = {*_parameters(operation, "path"), *_parameters(operation, "query")}
    for body in operation.get("requestBody", {}).get("content", {}).values():
        names |= _field_names(body["schema"])
    return {name for name in names if re.search(r"(^|_)ids?$", name)}


OPERATIONS = {
    (method.upper(), path): operation
    for path, methods in SPEC["paths"].items()
    for method, operation in methods.items()
}
ENDPOINTS = sorted(
    key for key, op in OPERATIONS.items() if _id_names(op) & {*COURSE_IDS, *ALIASES}
)
MANAGED = [
    ("DELETE", "/api/courses/{course_id}"),
    ("DELETE", "/api/courses/{course_id}/enrolment/students/{user_id}"),
    ("DELETE", "/api/documents/{document_id}"),
    ("GET", "/api/courses/{course_id}/enrolment"),
    ("GET", "/api/courses/{course_id}/outline"),
    ("GET", "/api/lessons/{lesson_id}/content"),
    ("PATCH", "/api/courses/{course_id}"),
    ("PATCH", "/api/courses/{course_id}/enrolment"),
    ("PATCH", "/api/courses/{course_id}/outline"),
    ("PATCH", "/api/lessons/{lesson_id}"),
    ("POST", "/api/chapters/{chapter_id}/test/generate"),
    ("POST", "/api/courses/{course_id}/content/generate"),
    ("POST", "/api/courses/{course_id}/documents"),
    ("POST", "/api/courses/{course_id}/enrolment/link"),
    ("POST", "/api/courses/{course_id}/outline/actions"),
    ("POST", "/api/courses/{course_id}/outline/generate"),
    ("POST", "/api/courses/{course_id}/publish"),
    ("POST", "/api/courses/{course_id}/reindex"),
    ("POST", "/api/documents/{document_id}/reindex"),
    ("POST", "/api/documents/{document_id}/retry"),
    ("POST", "/api/lessons/{lesson_id}/approve"),
]
READ = [e for e in ENDPOINTS if e not in MANAGED and e not in OWN_HISTORY]


def _value(name: str, schema: dict, ids: dict[str, str]) -> object:
    schema = _resolve(schema)
    known = ids.get(ALIASES.get(name, name))
    if schema.get("type") == "array":
        return [known] if known else []
    if known or "enum" in schema:
        return known or schema["enum"][0]
    return {"integer": 1, "boolean": False, "object": {}}.get(schema.get("type"), "What is a UTXO?")


def _headers(user: User | None) -> dict[str, str]:
    if user is None:
        return {}
    role = getattr(user.role, "value", user.role)
    return {"Authorization": f"Bearer {create_access_token(user.id, user.email, role)}"}


def _send(client: TestClient, endpoint: tuple[str, str], user: User | None, ids: dict[str, str]):
    """Call an endpoint with these ids and the smallest valid value for each required field."""
    method, path = endpoint
    operation = OPERATIONS[endpoint]
    fields, required = _body_fields(operation)
    query = {
        name: _value(name, p["schema"], ids)
        for name, p in _parameters(operation, "query").items()
        if p.get("required") or name in COURSE_IDS
    }
    body = {
        name: _value(name, schema, ids)
        for name, schema in fields.items()
        if name in required or name in COURSE_IDS or name in ALIASES
    }
    return client.request(
        method,
        path.format(**ids),
        params=query,
        json=body if fields else None,
        headers=_headers(user),
    )


def _answer(response) -> tuple[int, str]:
    """The answer without what changes at each call."""
    return response.status_code, _TIME.sub("TIME", _UUID.sub("ID", response.text))


def _make_course(db, owner: User) -> tuple[Course, dict[str, str]]:
    """A published course with one of everything, and the ids that lead to it."""
    course, [lesson] = make_course_with_lessons(db, n_lessons=1)
    course.owner_id = owner.id
    quiz = Quiz(id=str(uuid.uuid4()), scope="lesson", lesson_id=lesson.id)
    test_quiz = Quiz(id=str(uuid.uuid4()), scope="chapter_test")
    document = CourseDocument(
        id=str(uuid.uuid4()), course_id=course.id, filename="notes.pdf", section_tree_json="[]"
    )
    run = GenerationRun(id=str(uuid.uuid4()), course_id=course.id, doc_ids_json="[]", status="done")
    now = "2026-01-01T00:00:00+00:00"
    study = StudySession(user_id=owner.id, course_id=course.id, started_at=now, last_active_at=now)
    db.add_all([quiz, test_quiz, document, run, study])
    db.add(ChapterTest(chapter_id=lesson.chapter_id, title="Test", quizzes=[test_quiz]))
    db.commit()
    return course, {
        "course_id": course.id,
        "document_id": document.id,
        "chapter_id": lesson.chapter_id,
        "lesson_id": lesson.id,
        "quiz_id": quiz.id,
        "run_id": run.id,
        "session_id": study.id,
        "user_id": owner.id,
    }


@pytest.fixture
def course(db) -> tuple[Course, dict[str, str]]:
    return _make_course(db, make_user(db))


@pytest.fixture
def full_client(client, db, monkeypatch):
    """`client` with the debug endpoints. Feedback opens its own session."""

    @contextmanager
    def _session():
        yield db

    monkeypatch.setattr("app.api.feedback_api.get_db_context", _session)
    FULL_APP.dependency_overrides[get_db] = app.dependency_overrides[get_db]
    yield TestClient(FULL_APP)
    FULL_APP.dependency_overrides.clear()


def _unknown(ids: dict[str, str]) -> dict[str, str]:
    return {name: str(uuid.uuid4()) for name in ids}


def test_every_id_in_the_api_is_known():
    """An id with a new name is not tested until somebody says where it leads."""
    names = set().union(*(_id_names(op) for op in OPERATIONS.values()))
    path_names = set().union(*(_parameters(op, "path") for op in OPERATIONS.values()))
    assert names - COURSE_IDS - set(ALIASES) - OTHER_IDS == set()
    assert path_names - COURSE_IDS - OTHER_IDS == {"code"}
    assert len(READ) > 20
    assert set(MANAGED) <= set(ENDPOINTS)


@pytest.mark.parametrize("endpoint", READ, ids=" ".join)
def test_a_student_who_is_not_enrolled_gets_the_answer_of_an_unknown_id(
    full_client, db, course, endpoint
):
    _, ids = course
    stranger = make_user(db)

    answer = _answer(_send(full_client, endpoint, stranger, ids))

    assert answer[0] == 404
    assert answer == _answer(_send(full_client, endpoint, stranger, _unknown(ids)))


@pytest.mark.parametrize("reader", ["owner", "enrolled", "instructor", "admin"])
@pytest.mark.parametrize("endpoint", READ, ids=" ".join)
def test_who_can_read_the_course_gets_past_the_check(full_client, db, course, endpoint, reader):
    row, ids = course
    if reader == "enrolled":
        user = make_user(db)
        enrol(db, user, row)
    elif reader == "owner":
        user = db.get(User, row.owner_id)
    else:
        user = make_user(db, UserRole(reader))

    unknown = _answer(_send(full_client, endpoint, user, _unknown(ids)))

    assert unknown[0] == 404
    assert _answer(_send(full_client, endpoint, user, ids)) != unknown


@pytest.mark.parametrize("endpoint", MANAGED, ids=" ".join)
def test_enrolment_does_not_let_a_student_change_the_course(full_client, db, course, endpoint):
    row, ids = course
    enrolled, stranger = make_user(db), make_user(db)
    enrol(db, enrolled, row)

    answers = {
        _answer(_send(full_client, endpoint, user, sent))
        for user in (enrolled, stranger)
        for sent in (ids, _unknown(ids))
    }

    assert [status for status, _ in answers] == [403]


@pytest.mark.parametrize("endpoint", ENDPOINTS, ids=" ".join)
def test_an_anonymous_caller_is_refused(full_client, course, endpoint):
    assert _send(full_client, endpoint, None, course[1]).status_code == 401


@pytest.mark.parametrize(
    "endpoint",
    [e for e in ENDPOINTS if set(_body_fields(OPERATIONS[e])[0]) & {*COURSE_IDS, *ALIASES}],
    ids=" ".join,
)
def test_ids_of_another_course_in_the_body_are_unknown_ids(full_client, db, course, endpoint):
    """The caller manages the course it names, and adds ids of a course it cannot read."""
    caller = make_user(db)
    _, foreign = course

    # A new course for each call, because some of them change it.
    answers = [
        _answer(
            _send(full_client, endpoint, caller, {**ids, "course_id": _make_course(db, caller)[0].id})
        )
        for ids in (foreign, _unknown(foreign))
    ]

    assert answers[0] == answers[1]


def _listed(client: TestClient, user: User) -> list[dict]:
    """Every course of the list, read one page at a time."""
    found: list[dict] = []
    params: dict = {"limit": 1}
    while True:
        page = client.get("/api/courses", params=params, headers=_headers(user)).json()
        found += page["items"]
        assert page["has_more"] == (page["next_cursor"] is not None)
        if not page["has_more"]:
            assert len(found) == len({item["id"] for item in found})
            return found
        params["cursor"] = page["next_cursor"]


def test_the_list_has_only_the_courses_a_user_can_read(client, db):
    student, owner = make_user(db), make_user(db)
    attended, _ = _make_course(db, owner)
    own, _ = _make_course(db, student)
    _make_course(db, owner)
    enrol(db, student, attended)

    assert {c["id"] for c in _listed(client, student)} == {own.id, attended.id}
    assert _listed(client, make_user(db)) == []
    assert len(_listed(client, owner)) == 2
    assert len(_listed(client, make_user(db, UserRole.INSTRUCTOR))) == 3


def test_a_student_keeps_their_own_history_of_a_course_they_can_no_longer_read(client, db, course):
    row, ids = course
    student, stranger = make_user(db), make_user(db)
    db.add(QuizAttempt(quiz_id=ids["quiz_id"], user_id=student.id, score_pct=80, passed=True))
    db.add(Certificate(user_id=student.id, course_id=row.id, code="CODE", verification_hash="hash"))
    db.commit()
    attempts = ("GET", "/api/users/me/quiz-attempts")
    certificates = ("GET", "/api/users/me/certificates")

    assert len(_send(client, attempts, student, ids).json()) == 1
    assert "CODE" in _send(client, certificates, student, ids).text
    assert _send(client, attempts, stranger, ids).json() == []
    assert "CODE" not in _send(client, certificates, stranger, ids).text


@pytest.mark.usefixtures("enforce_foreign_keys")
def test_enrolments_go_with_the_course_and_with_the_student(client, db, course):
    row, ids = course
    leaver, student = make_user(db), make_user(db)
    enrol(db, leaver, row)
    enrol(db, student, row)

    db.delete(leaver)
    db.commit()
    assert [e.user_id for e in db.query(Enrolment)] == [student.id]

    admin = make_user(db, UserRole.ADMIN)
    assert _send(client, ("DELETE", "/api/courses/{course_id}"), admin, ids).is_success
    assert db.query(Enrolment).count() == 0
    assert _send(client, ("GET", "/api/courses/{course_id}"), admin, ids).status_code == 404
