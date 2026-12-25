"""Who can build a course (issue #211): its owner, instructors and admins.

Every endpoint guarded by require_course_manager is called by each kind of user.
"""
import importlib
import pkgutil
import uuid
from types import SimpleNamespace

import pytest

from app import api
from app.api import content_api, documents_api, outline_api
from app.core.config import create_access_token
from app.db.models import (
    Chapter,
    Course,
    CourseDocument,
    GenerationRun,
    Lesson,
    OptionChoice,
    Question,
    QuestionType,
    Quiz,
    QuizScope,
    UserRole,
)
from app.main import app
from app.middleware.course_access import require_course_manager
from app.services import document_service
from app.workers import pipeline
from tests.conftest import enrol, make_course_with_lessons, make_user

pytestmark = pytest.mark.integration

_PDF = {"file": ("notes.pdf", b"%PDF-1.4 test", "application/pdf")}

# (method, path) -> (request arguments, status for a user who manages the course)
_ENDPOINTS = {
    ("PATCH", "/api/courses/{course_id}"): ({"json": {"title": "New"}}, 200),
    ("DELETE", "/api/courses/{course_id}"): ({}, 200),
    ("POST", "/api/courses/{course_id}/reindex"): ({}, 200),
    ("POST", "/api/courses/{course_id}/documents"): ({"files": _PDF}, 201),
    ("POST", "/api/documents/{document_id}/retry"): ({}, 200),
    ("POST", "/api/documents/{document_id}/reindex"): ({}, 200),
    ("DELETE", "/api/documents/{document_id}"): ({}, 200),
    ("POST", "/api/courses/{course_id}/outline/generate"): ({"json": {}}, 202),
    ("GET", "/api/courses/{course_id}/outline"): ({}, 200),
    ("PATCH", "/api/courses/{course_id}/outline"): ({"json": {"chapters": []}}, 200),
    ("POST", "/api/courses/{course_id}/outline/actions"): (
        {"json": {"action": "create_chapter", "title": "New"}}, 200),
    ("POST", "/api/courses/{course_id}/content/generate"): ({"json": {}}, 202),
    ("POST", "/api/courses/{course_id}/publish"): ({}, 200),
    ("GET", "/api/lessons/{lesson_id}/content"): ({}, 200),
    ("PATCH", "/api/lessons/{lesson_id}"): ({"json": {"title": "New"}}, 200),
    ("POST", "/api/lessons/{lesson_id}/approve"): ({}, 200),
    ("POST", "/api/chapters/{chapter_id}/test/generate"): ({}, 200),
}
_CASES = [pytest.param(*key, *value, id=" ".join(key)) for key, value in _ENDPOINTS.items()]


def _headers(user) -> dict:
    return {"Authorization": f"Bearer {create_access_token(user.id, user.email, user.role)}"}


def _seed_course(db, tmp_path, owner_id):
    """A draft chapter with a published and a draft lesson, a quiz, an ingested and a failed document."""
    course, (lesson, draft) = make_course_with_lessons(db)
    course.owner_id = owner_id
    draft.status = "draft"
    chapter = db.query(Chapter).filter(Chapter.id == lesson.chapter_id).one()
    chapter.status = "draft"
    quiz = Quiz(id=str(uuid.uuid4()), scope=QuizScope.LESSON, title="Quiz", lesson_id=lesson.id)
    question = Question(id=str(uuid.uuid4()), quiz_id=quiz.id, qtype=QuestionType.MCQ,
                        prompt="Why?", order_index=0)
    option = OptionChoice(id=str(uuid.uuid4()), question_id=question.id, label="A", is_correct=True)
    document = CourseDocument(id=str(uuid.uuid4()), course_id=course.id, filename="source.pdf",
                              mime_type="application/pdf", size=13, status="ready")
    failed = CourseDocument(id=str(uuid.uuid4()), course_id=course.id, filename="source.pdf",
                            mime_type="application/pdf", size=13, status="error")
    db.add_all([quiz, question, option, document, failed])
    db.commit()

    (tmp_path / course.id).mkdir()
    for doc in (document, failed):
        (tmp_path / course.id / f"{doc.id}_source.pdf").write_bytes(b"%PDF-1.4 test")
    (tmp_path / f"{document.id}_contingency.jsonl").write_text("{}\n")
    return SimpleNamespace(course_id=course.id, document_id=document.id, failed_id=failed.id,
                           chapter_id=chapter.id, lesson_id=lesson.id, draft_id=draft.id)


@pytest.fixture
def seed(db, tmp_path, monkeypatch):
    async def _no_job(*_args, **_kwargs):
        return None

    monkeypatch.setattr(app.state, "arq_pool", None, raising=False)
    monkeypatch.setattr(documents_api, "UPLOADS_DIR", tmp_path)
    monkeypatch.setattr(pipeline, "UPLOADS_DIR", tmp_path)
    monkeypatch.setattr(pipeline, "QVAC_INGEST_DIR", tmp_path)
    monkeypatch.setattr(pipeline, "run", _no_job)
    monkeypatch.setattr(pipeline, "reindex_qvac", _no_job)
    monkeypatch.setattr(outline_api, "_run_outline_bg", _no_job)
    monkeypatch.setattr(content_api, "_run_content_bg", _no_job)
    monkeypatch.setattr(document_service, "_qvac_delete_workspace_chunks", lambda *args: None)
    return lambda owner_id: _seed_course(db, tmp_path, owner_id)


def _call(client, method, path, ids, headers, kwargs):
    if path.startswith("/api/documents/{document_id}/retry"):  # only a failed document can be retried
        path = path.replace("{document_id}", "{failed_id}")
    return client.request(method, path.format(**vars(ids)), headers=headers, **kwargs)


def test_matrix_covers_every_guarded_endpoint():
    guarded = {
        (method, route.path)
        for info in pkgutil.iter_modules(api.__path__, "app.api.")
        if hasattr(module := importlib.import_module(info.name), "router")
        for route in module.router.routes
        for method in route.methods
        if any(d.call is require_course_manager for d in route.dependant.dependencies)
    }
    assert guarded == set(_ENDPOINTS)


@pytest.mark.parametrize("method, path, kwargs, success", _CASES)
@pytest.mark.parametrize("caller", ["owner", "instructor", "admin"])
def test_owner_and_reviewers_are_allowed(client, db, seed, caller, method, path, kwargs, success):
    owner = make_user(db)
    ids = seed(owner.id)
    user = owner if caller == "owner" else make_user(db, UserRole(caller))

    resp = _call(client, method, path, ids, _headers(user), kwargs)
    assert resp.status_code == success, resp.text


@pytest.mark.parametrize("method, path, kwargs, success", _CASES)
def test_other_students_and_anonymous_are_refused(
    client, db, seed, method, path, kwargs, success
):
    """The other student owns a course too, and names it in the query: it must not count."""
    ids = seed(make_user(db).id)
    other = make_user(db)
    own = seed(other.id)
    path = f"{path}?course_id={own.course_id}"

    assert _call(client, method, path, ids, _headers(other), kwargs).status_code == 403
    assert _call(client, method, path, ids, {}, kwargs).status_code == 401


@pytest.mark.parametrize("method, path, kwargs, success", _CASES)
def test_course_without_owner_stays_reviewer_only(
    client, db, seed, method, path, kwargs, success
):
    ids = seed(None)
    student, instructor = make_user(db), make_user(db, UserRole.INSTRUCTOR)

    assert _call(client, method, path, ids, _headers(student), kwargs).status_code == 403
    assert _call(client, method, path, ids, _headers(instructor), kwargs).status_code == success


def test_unknown_id_and_invalid_body_do_not_change_the_refusal(client, db, seed):
    """403 for a student, 404 or 422 only for users who pass the check."""
    ids = seed(None)
    student, admin = _headers(make_user(db)), _headers(make_user(db, UserRole.ADMIN))
    unknown = f"/api/documents/{uuid.uuid4()}/retry"

    assert client.post(unknown, headers=student).status_code == 403
    assert client.post(unknown, headers=admin).status_code == 404
    bad_body = f"/api/courses/{ids.course_id}"
    assert client.patch(bad_body, json={}, headers=student).status_code == 403
    assert client.patch(bad_body, json={}, headers=admin).status_code == 422


def test_ids_from_another_course_are_rejected(client, db, seed):
    owner = make_user(db)
    ids, foreign = seed(owner.id), seed(make_user(db).id)
    headers = _headers(owner)
    base = f"/api/courses/{ids.course_id}"

    def post(path, body):
        return client.post(base + path, json=body, headers=headers).status_code

    assert post("/outline/generate", {"doc_ids": [ids.document_id, foreign.document_id]}) == 422
    assert post("/content/generate", {"lesson_ids": [ids.lesson_id, foreign.lesson_id]}) == 422
    assert db.query(GenerationRun).count() == 0
    for action in (
        {"action": "rename_chapter", "chapter_id": foreign.chapter_id, "title": "Taken"},
        {"action": "delete_lesson", "lesson_id": foreign.lesson_id},
        {"action": "move_lesson", "lesson_id": foreign.lesson_id,
         "target_chapter_id": ids.chapter_id},
        {"action": "move_lesson", "lesson_id": ids.lesson_id,
         "target_chapter_id": foreign.chapter_id},
    ):
        assert post("/outline/actions", action) == 404, action

    patch = {"chapters": [
        {"id": foreign.chapter_id, "delete": True},
        {"id": ids.chapter_id, "lessons": [{"id": foreign.lesson_id, "delete": True}]},
    ]}
    assert client.patch(f"{base}/outline", json=patch, headers=headers).status_code == 200

    db.expire_all()
    assert db.get(Chapter, foreign.chapter_id).title == "Test Chapter"
    assert db.get(Lesson, foreign.lesson_id).chapter_id == foreign.chapter_id
    assert db.get(Lesson, ids.lesson_id).chapter_id == ids.chapter_id


def test_owner_sees_drafts_and_other_students_do_not(client, db, seed):
    owner = make_user(db)
    ids = seed(owner.id)
    lessons = f"/api/courses/{ids.course_id}/lessons"
    draft = f"/api/lessons/{ids.draft_id}"

    listed = client.get(lessons, headers=_headers(owner)).json()
    assert {item["id"] for item in listed} == {ids.lesson_id, ids.draft_id}
    assert client.get(draft, headers=_headers(owner)).status_code == 200

    student = make_user(db)
    enrol(db, student, db.get(Course, ids.course_id))
    other = _headers(student)
    assert client.get(lessons, headers=other).json() == []
    assert client.get(draft, headers=other).status_code == 404
    # Published, but its chapter is still a draft.
    assert client.get(f"/api/lessons/{ids.lesson_id}", headers=other).status_code == 404


@pytest.mark.parametrize("path", [
    "/api/courses/{course_id}/reindex",
    "/api/documents/{document_id}/retry",
    "/api/documents/{document_id}/reindex",
    "/api/courses/{course_id}/outline/generate",
    "/api/courses/{course_id}/content/generate",
])
def test_expensive_jobs_are_rate_limited(client, db, seed, path):
    owner = make_user(db)
    ids = seed(owner.id)
    codes = [
        _call(client, "POST", path, ids, _headers(owner), {"json": {}}).status_code
        for _ in range(11)
    ]
    assert 429 not in codes[:10]
    assert codes[10] == 429
