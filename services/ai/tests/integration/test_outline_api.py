"""Integration tests for outline API endpoints (Phase 2).

POST   /api/courses/{id}/outline/generate
GET    /api/courses/{id}/outline
PATCH  /api/courses/{id}/outline
GET    /api/generation-runs/{run_id}

Uses the in-memory SQLite fixtures from conftest. LLM calls are mocked so no
real QVAC service is needed.
"""
import json
import uuid
from unittest.mock import AsyncMock, patch

import pytest
from arq.jobs import JobStatus

from app.db.models import (
    Chapter,
    ChunkParent,
    CourseDocument,
    DocumentStatus,
    GenerationRun,
    GenerationRunStatus,
    Lesson,
    UserRole,
)
from app.core.config import create_access_token
from tests.conftest import make_course_with_lessons, make_user
from app.db.models import Quiz, QuizScope, UserRole


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_ready_doc(db, course_id, tree=None):
    doc = CourseDocument(
        id=str(uuid.uuid4()),
        course_id=course_id,
        filename="test.pdf",
        size=1000,
        status=DocumentStatus.READY,
        section_tree_json=json.dumps(tree) if tree is not None else None,
    )
    db.add(doc)
    db.commit()
    db.refresh(doc)
    return doc


def _make_run(db, course_id, status=GenerationRunStatus.DONE):
    run = GenerationRun(
        id=str(uuid.uuid4()),
        course_id=course_id,
        doc_ids_json=json.dumps([]),
        status=status,
        prompt_version="v1",
        created_at="2026-01-01T00:00:00",
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    return run


def _make_draft_chapter(db, course_id, title="Draft Chapter", order_index=0):
    chapter = Chapter(
        id=str(uuid.uuid4()),
        course_id=course_id,
        title=title,
        order_index=order_index,
        status="draft",
    )
    db.add(chapter)
    db.flush()
    lesson = Lesson(
        id=str(uuid.uuid4()),
        chapter_id=chapter.id,
        title="Draft Lesson",
        content="",
        order_index=0,
        status="draft",
        source_refs_json=json.dumps(["chunk1"]),
    )
    db.add(lesson)
    db.commit()
    db.refresh(chapter)
    db.refresh(lesson)
    return chapter, lesson


# ---------------------------------------------------------------------------
# GET /api/courses/{id}/outline — empty
# ---------------------------------------------------------------------------

@pytest.fixture
def auth_headers(db) -> dict:
    """Outline generate/patch are instructor/admin only; the GET reads work for
    any authenticated user, so an instructor token covers every case here."""
    user = make_user(db, UserRole.INSTRUCTOR)
    role = getattr(user.role, "value", user.role)
    return {"Authorization": f"Bearer {create_access_token(user.id, user.email, role)}"}


@pytest.fixture
def student_headers(db) -> dict:
    user = make_user(db, UserRole.STUDENT)
    role = getattr(user.role, "value", user.role)
    return {"Authorization": f"Bearer {create_access_token(user.id, user.email, role)}"}


@pytest.fixture
def reviewer_headers(db) -> dict:
    user = make_user(db, role=UserRole.INSTRUCTOR)
    role = getattr(user.role, "value", user.role)
    return {"Authorization": f"Bearer {create_access_token(user.id, user.email, role)}"}


@pytest.fixture
def student_headers(db) -> dict:
    user = make_user(db)
    role = getattr(user.role, "value", user.role)
    return {"Authorization": f"Bearer {create_access_token(user.id, user.email, role)}"}


@pytest.mark.integration
def test_get_outline_empty(client, db, auth_headers):
    course, _ = make_course_with_lessons(db, n_lessons=0)
    db.query(Chapter).delete()
    db.commit()

    resp = client.get(f"/api/courses/{course.id}/outline", headers=auth_headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["course_id"] == course.id
    assert body["chapters"] == []


# ---------------------------------------------------------------------------
# GET /api/courses/{id}/outline — with chapters
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_get_outline_returns_draft_and_published_chapters(client, db, auth_headers):
    """After publishing, the review page still builds the chapter tests and corrects the lessons."""
    course, _ = make_course_with_lessons(db)
    _make_draft_chapter(db, course.id, order_index=1)

    resp = client.get(f"/api/courses/{course.id}/outline", headers=auth_headers)
    assert resp.status_code == 200
    published, draft = resp.json()["chapters"]
    assert (published["title"], published["status"]) == ("Test Chapter", "published")
    assert (draft["title"], draft["status"]) == ("Draft Chapter", "draft")
    assert len(draft["lessons"]) == 1
    assert draft["lessons"][0]["source_refs"] == ["chunk1"]


# ---------------------------------------------------------------------------
# GET /api/courses/{id}/outline — 404 for unknown course
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_get_outline_unknown_course_404(client, db, auth_headers):
    resp = client.get(f"/api/courses/{uuid.uuid4()}/outline", headers=auth_headers)
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# POST /api/courses/{id}/outline/generate
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_generate_outline_enqueues_and_returns_run_id(client, db, auth_headers):
    course, _ = make_course_with_lessons(db)
    _make_ready_doc(db, course.id)

    # BackgroundTasks will try to call generate_outline; patch it out.
    with patch(
        "app.api.outline_api._run_outline_bg", new_callable=AsyncMock
    ) as mock_bg:
        resp = client.post(
            f"/api/courses/{course.id}/outline/generate",
            headers=auth_headers,
            json={},
        )

    assert resp.status_code == 202
    body = resp.json()
    assert "run_id" in body
    assert body["status"] == GenerationRunStatus.QUEUED

    # GenerationRun persisted
    run = db.query(GenerationRun).filter(GenerationRun.id == body["run_id"]).first()
    assert run is not None
    assert run.course_id == course.id


@pytest.mark.integration
def test_generate_outline_no_ready_docs_422(client, db, auth_headers):
    course, _ = make_course_with_lessons(db)
    # no documents at all

    resp = client.post(f"/api/courses/{course.id}/outline/generate", json={}, headers=auth_headers)
    assert resp.status_code == 422


@pytest.mark.integration
def test_generate_outline_unknown_course_404(client, db, auth_headers):
    resp = client.post(
        f"/api/courses/{uuid.uuid4()}/outline/generate", json={},
        headers=auth_headers,
    )
    assert resp.status_code == 404


@pytest.mark.integration
def test_generate_outline_requires_confirmation_before_replacing_human_edits(
    client, db, auth_headers
):
    course, _ = make_course_with_lessons(db)
    document = _make_ready_doc(db, course.id)
    chapter, _ = _make_draft_chapter(db, course.id)
    chapter.is_human_modified = True
    db.commit()

    rejected = client.post(
        f"/api/courses/{course.id}/outline/generate", headers=auth_headers, json={}
    )
    assert rejected.status_code == 422

    with patch("app.api.outline_api._run_outline_bg", new_callable=AsyncMock):
        accepted = client.post(
            f"/api/courses/{course.id}/outline/generate", headers=auth_headers,
            json={"doc_ids": [document.id], "confirm_human_overwrite": True},
        )
    assert accepted.status_code == 202


@pytest.mark.integration
def test_generate_outline_forbidden_for_student(client, db, student_headers):
    course, _ = make_course_with_lessons(db)
    _make_ready_doc(db, course.id)
    resp = client.post(
        f"/api/courses/{course.id}/outline/generate", json={}, headers=student_headers
    )
    assert resp.status_code == 403


@pytest.mark.integration
def test_patch_outline_forbidden_for_student(client, db, student_headers):
    course, _ = make_course_with_lessons(db)
    chapter, _ = _make_draft_chapter(db, course.id)
    resp = client.patch(
        f"/api/courses/{course.id}/outline",
        headers=student_headers,
        json={"chapters": [{"id": chapter.id, "delete": True, "lessons": []}]},
    )
    assert resp.status_code == 403


@pytest.mark.integration
def test_generate_outline_rejects_doc_ids_from_another_course(client, db, auth_headers):
    course, _ = make_course_with_lessons(db)
    _make_ready_doc(db, course.id)
    other_course, _ = make_course_with_lessons(db)
    foreign_doc = _make_ready_doc(db, other_course.id)

    resp = client.post(
        f"/api/courses/{course.id}/outline/generate",
        json={"doc_ids": [foreign_doc.id]},
        headers=auth_headers,
    )
    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# PATCH /api/courses/{id}/outline — rename
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_patch_outline_renames_chapter(client, db, auth_headers):
    course, _ = make_course_with_lessons(db)
    chapter, lesson = _make_draft_chapter(db, course.id, order_index=1)

    resp = client.patch(
        f"/api/courses/{course.id}/outline",
        headers=auth_headers,
        json={
            "chapters": [
                {
                    "id": chapter.id,
                    "title": "Renamed Chapter",
                    "lessons": [
                        {"id": lesson.id, "title": "Renamed Lesson"}
                    ],
                }
            ]
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["chapters"][1]["title"] == "Renamed Chapter"
    assert body["chapters"][1]["lessons"][0]["title"] == "Renamed Lesson"


# ---------------------------------------------------------------------------
# PATCH /api/courses/{id}/outline — reorder
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_patch_outline_reorders_chapters(client, db, auth_headers):
    course, _ = make_course_with_lessons(db)
    ch0, _ = _make_draft_chapter(db, course.id, title="Chapter A", order_index=0)
    ch1, _ = _make_draft_chapter(db, course.id, title="Chapter B", order_index=1)

    resp = client.patch(
        f"/api/courses/{course.id}/outline",
        headers=auth_headers,
        json={
            "chapters": [
                {"id": ch0.id, "order_index": 1, "lessons": []},
                {"id": ch1.id, "order_index": 0, "lessons": []},
            ]
        },
    )
    assert resp.status_code == 200

    db.refresh(ch0)
    db.refresh(ch1)
    assert ch0.order_index == 1
    assert ch1.order_index == 0


@pytest.mark.integration
@pytest.mark.parametrize("change", ["chapter", "lesson"])
def test_patched_items_are_protected_from_regeneration(client, db, auth_headers, change):
    course, _ = make_course_with_lessons(db)
    chapter, lesson = _make_draft_chapter(db, course.id)
    _make_ready_doc(db, course.id)
    patch_body = {"id": chapter.id}
    if change == "chapter":
        patch_body.update(title="By hand", description="By hand", order_index=3)
    else:
        patch_body["lessons"] = [
            {"id": lesson.id, "title": "By hand", "description": "By hand", "order_index": 2}
        ]
    resp = client.patch(
        f"/api/courses/{course.id}/outline", headers=auth_headers, json={"chapters": [patch_body]})
    assert resp.status_code == 200
    db.expire_all()
    edited = chapter if change == "chapter" else lesson
    assert (edited.title, edited.description) == ("By hand", "By hand")

    with patch("app.api.outline_api._run_outline_bg", new_callable=AsyncMock) as job:
        resp = client.post(f"/api/courses/{course.id}/outline/generate", headers=auth_headers, json={})

    assert resp.status_code == 422
    job.assert_not_called()


@pytest.mark.integration
def test_patch_outline_ignores_chapters_and_lessons_of_another_course(client, db, auth_headers):
    course, _ = make_course_with_lessons(db)
    chapter, _ = _make_draft_chapter(db, course.id)
    other, _ = make_course_with_lessons(db)
    other_chapter, other_lesson = _make_draft_chapter(db, other.id)

    resp = client.patch(f"/api/courses/{course.id}/outline", headers=auth_headers, json={"chapters": [
        {"id": other_chapter.id, "delete": True},
        {"id": chapter.id, "lessons": [{"id": other_lesson.id, "delete": True}]},
    ]})

    assert resp.status_code == 200
    db.expire_all()
    assert db.query(Chapter).filter_by(id=other_chapter.id).one().lessons[0].id == other_lesson.id


@pytest.mark.integration
def test_a_chapter_added_after_a_patch_delete_comes_last(client, db, auth_headers):
    course, _ = make_course_with_lessons(db)
    first, _ = _make_draft_chapter(db, course.id, title="First", order_index=1)
    _make_draft_chapter(db, course.id, title="Second", order_index=2)
    url = f"/api/courses/{course.id}/outline"

    client.patch(url, headers=auth_headers, json={"chapters": [{"id": first.id, "delete": True}]})
    resp = client.post(f"{url}/actions", headers=auth_headers, json={"action": "create_chapter", "title": "New"})

    assert [(ch["order_index"], ch["title"]) for ch in resp.json()["chapters"]] == [
        (0, "Test Chapter"), (1, "Second"), (2, "New")]


@pytest.mark.integration
@pytest.mark.parametrize("method, path", [("patch", "outline"), ("post", "outline/actions")])
def test_editing_the_outline_of_an_unknown_course_404(client, auth_headers, method, path):
    body = {"chapters": []} if method == "patch" else {"action": "create_chapter"}
    resp = client.request(method, f"/api/courses/{uuid.uuid4()}/{path}", headers=auth_headers, json=body)
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# PATCH /api/courses/{id}/outline — delete chapter
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_patch_outline_deletes_chapter(client, db, auth_headers):
    course, _ = make_course_with_lessons(db)
    chapter, lesson = _make_draft_chapter(db, course.id)

    resp = client.patch(
        f"/api/courses/{course.id}/outline",
        headers=auth_headers,
        json={"chapters": [{"id": chapter.id, "delete": True, "lessons": []}]},
    )
    assert resp.status_code == 200
    assert [ch["title"] for ch in resp.json()["chapters"]] == ["Test Chapter"]

    assert db.query(Chapter).filter(Chapter.id == chapter.id).first() is None
    assert db.query(Lesson).filter(Lesson.id == lesson.id).first() is None


# ---------------------------------------------------------------------------
# PATCH /api/courses/{id}/outline — delete lesson only
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_patch_outline_deletes_lesson(client, db, auth_headers):
    course, _ = make_course_with_lessons(db)
    chapter, lesson = _make_draft_chapter(db, course.id)

    resp = client.patch(
        f"/api/courses/{course.id}/outline",
        headers=auth_headers,
        json={
            "chapters": [
                {
                    "id": chapter.id,
                    "lessons": [{"id": lesson.id, "delete": True}],
                }
            ]
        },
    )
    assert resp.status_code == 200
    assert db.query(Lesson).filter(Lesson.id == lesson.id).first() is None
    # Chapter still exists
    assert db.query(Chapter).filter(Chapter.id == chapter.id).first() is not None


@pytest.mark.integration
def test_patch_outline_deletes_two_lessons_of_a_chapter(client, db, auth_headers):
    """Deleting the first renumbers the second, which is deleted too."""
    course, _ = make_course_with_lessons(db)
    chapter, lesson = _make_draft_chapter(db, course.id)
    db.add(Lesson(id=str(uuid.uuid4()), chapter_id=chapter.id, title="Second", content="c", order_index=1))
    db.commit()
    ids = [row.id for row in db.query(Lesson.id).filter_by(chapter_id=chapter.id)]

    resp = client.patch(
        f"/api/courses/{course.id}/outline",
        headers=auth_headers,
        json={"chapters": [{"id": chapter.id, "lessons": [{"id": i, "delete": True} for i in ids]}]},
    )

    assert len(ids) == 2
    assert resp.status_code == 200
    assert db.query(Lesson).filter_by(chapter_id=chapter.id).count() == 0


# ---------------------------------------------------------------------------
# GET /api/generation-runs/{run_id}
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_get_generation_run_returns_status(client, db, auth_headers):
    course, _ = make_course_with_lessons(db)
    run = _make_run(db, course.id, status=GenerationRunStatus.DONE)

    resp = client.get(f"/api/generation-runs/{run.id}", headers=auth_headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["id"] == run.id
    assert body["status"] == GenerationRunStatus.DONE
    assert body["course_id"] == course.id


@pytest.mark.integration
def test_get_generation_run_unknown_404(client, db, auth_headers):
    resp = client.get(f"/api/generation-runs/{uuid.uuid4()}", headers=auth_headers)
    assert resp.status_code == 404


@pytest.mark.integration
def test_get_generation_run_running_has_stage(client, db, auth_headers):
    course, _ = make_course_with_lessons(db)
    run = GenerationRun(
        id=str(uuid.uuid4()),
        course_id=course.id,
        doc_ids_json=json.dumps([]),
        status=GenerationRunStatus.RUNNING,
        stage="map_1/2",
        prompt_version="v1",
        created_at="2026-01-01T00:00:00",
    )
    db.add(run)
    db.commit()

    resp = client.get(f"/api/generation-runs/{run.id}", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["stage"] == "map_1/2"


@pytest.mark.integration
@pytest.mark.parametrize("path", ["generation-runs/{run}", "courses/{course}/outline"])
def test_reading_a_run_whose_worker_died_shows_it_ended(client, db, auth_headers, monkeypatch, path):
    """Nobody has to restart anything: the review page polls until the run ends."""
    course, _ = make_course_with_lessons(db)
    run = _make_run(db, course.id, status=GenerationRunStatus.RUNNING)
    monkeypatch.setattr("app.services.generation_run_service.SECOND_LOOK_SECONDS", 0)
    monkeypatch.setattr("app.services.generation_run_service.Job.status",
                        AsyncMock(return_value=JobStatus.not_found))
    monkeypatch.setattr(client.app.state, "arq_pool", object(), raising=False)

    body = client.get(f"/api/{path.format(run=run.id, course=course.id)}", headers=auth_headers).json()

    shown = body.get("generation_run", body)
    assert shown["status"] == GenerationRunStatus.ERROR
    assert "Start it again" in shown["error_message"]


@pytest.fixture
def start(client, db, auth_headers, monkeypatch):
    """Ask for a generation of a course that has a ready document and a draft lesson."""
    monkeypatch.setattr("app.api.outline_api._run_outline_bg", AsyncMock())
    monkeypatch.setattr("app.api.content_api._run_content_bg", AsyncMock())

    def _start(course, kind="outline"):
        return client.post(f"/api/courses/{course.id}/{kind}/generate", headers=auth_headers, json={})

    return _start


@pytest.fixture
def generable_course(db):
    course, _ = make_course_with_lessons(db)
    _make_ready_doc(db, course.id)
    _make_draft_chapter(db, course.id)
    return course


@pytest.mark.integration
@pytest.mark.parametrize("first", ["outline", "content"])
@pytest.mark.parametrize("second", ["outline", "content"])
def test_a_second_run_on_a_course_is_refused(db, start, generable_course, first, second):
    assert start(generable_course, first).status_code == 202

    refused = start(generable_course, second)

    assert refused.status_code == 409
    assert "already running" in refused.json()["error"]["message"]
    assert db.query(GenerationRun).count() == 1


@pytest.mark.integration
@pytest.mark.parametrize("ended", [GenerationRunStatus.DONE, GenerationRunStatus.ERROR])
def test_a_finished_run_or_another_course_does_not_block_a_new_run(db, start, generable_course, ended):
    other, _ = make_course_with_lessons(db)
    _make_run(db, other.id, status=GenerationRunStatus.RUNNING)
    _make_run(db, generable_course.id, status=ended)

    assert start(generable_course).status_code == 202


@pytest.mark.integration
@pytest.mark.parametrize("kind", ["outline", "content"])
def test_a_run_whose_worker_died_does_not_block_the_course(client, db, start, generable_course, monkeypatch, kind):
    dead = _make_run(db, generable_course.id, status=GenerationRunStatus.RUNNING)
    queue = AsyncMock()
    monkeypatch.setattr("app.services.generation_run_service.SECOND_LOOK_SECONDS", 0)
    monkeypatch.setattr("app.services.generation_run_service.Job.status",
                        AsyncMock(return_value=JobStatus.queued))
    monkeypatch.setattr(client.app.state, "arq_pool", queue, raising=False)

    response = start(generable_course, kind)

    assert response.status_code == 202
    db.expire_all()
    assert db.get(GenerationRun, dead.id).status == GenerationRunStatus.ERROR
    # The run is recognised in the queue by its id.
    assert queue.enqueue_job.await_args.kwargs["_job_id"] == response.json()["run_id"]


# ---------------------------------------------------------------------------
# POST /api/courses/{id}/outline/actions — manual restructuring
# ---------------------------------------------------------------------------

@pytest.mark.integration
def test_outline_actions_require_reviewer(client, db, student_headers):
    course, _ = make_course_with_lessons(db)
    resp = client.post(
        f"/api/courses/{course.id}/outline/actions",
        headers=student_headers,
        json={"action": "create_chapter", "title": "Manual"},
    )
    assert resp.status_code == 403


@pytest.mark.integration
def test_create_and_rename_items_marks_human_provenance(client, db, reviewer_headers):
    course, _ = make_course_with_lessons(db)
    created = client.post(
        f"/api/courses/{course.id}/outline/actions", headers=reviewer_headers,
        json={"action": "create_chapter", "title": "Manual chapter"},
    )
    assert created.status_code == 200
    chapter = created.json()["chapters"][-1]
    assert chapter["is_human_modified"] is True
    assert chapter["human_modified_at"]

    renamed_chapter = client.post(
        f"/api/courses/{course.id}/outline/actions", headers=reviewer_headers,
        json={"action": "rename_chapter", "chapter_id": chapter["id"], "title": "Renamed chapter"},
    )
    assert renamed_chapter.json()["chapters"][-1]["title"] == "Renamed chapter"

    lesson_resp = client.post(
        f"/api/courses/{course.id}/outline/actions", headers=reviewer_headers,
        json={"action": "create_lesson", "chapter_id": chapter["id"], "title": "Manual lesson"},
    )
    lesson = lesson_resp.json()["chapters"][-1]["lessons"][0]
    renamed = client.post(
        f"/api/courses/{course.id}/outline/actions", headers=reviewer_headers,
        json={"action": "rename_lesson", "lesson_id": lesson["id"], "title": "Renamed"},
    )
    assert renamed.json()["chapters"][-1]["lessons"][0]["title"] == "Renamed"
    assert renamed.json()["chapters"][-1]["lessons"][0]["is_human_modified"] is True

    chapter_ids = [item["id"] for item in renamed.json()["chapters"]]
    reordered = client.post(
        f"/api/courses/{course.id}/outline/actions", headers=reviewer_headers,
        json={"action": "reorder_chapters", "ordered_ids": list(reversed(chapter_ids))},
    )
    assert [item["id"] for item in reordered.json()["chapters"]] == list(reversed(chapter_ids))

    deleted = client.post(
        f"/api/courses/{course.id}/outline/actions", headers=reviewer_headers,
        json={"action": "delete_lesson", "lesson_id": lesson["id"]},
    )
    assert all(not item["lessons"] for item in deleted.json()["chapters"] if item["id"] == chapter["id"])


@pytest.mark.integration
def test_reorder_and_move_lesson_preserve_content_quiz_and_sources(client, db, reviewer_headers):
    course, lessons = make_course_with_lessons(db)
    source = lessons[0].chapter
    source.status = "draft"
    lessons[0].source_refs_json = json.dumps(["source-1"])
    quiz = Quiz(id=str(uuid.uuid4()), scope=QuizScope.LESSON, lesson_id=lessons[0].id, title="Quiz")
    target = Chapter(id=str(uuid.uuid4()), course_id=course.id, title="Target", order_index=1, status="draft")
    target_lesson = Lesson(
        id=str(uuid.uuid4()), chapter=target, title="Existing target lesson",
        content="Existing.", order_index=0, status="draft",
    )
    db.add_all([quiz, target, target_lesson])
    db.commit()

    reordered = client.post(
        f"/api/courses/{course.id}/outline/actions", headers=reviewer_headers,
        json={"action": "reorder_lessons", "chapter_id": source.id,
              "ordered_ids": [lessons[1].id, lessons[0].id]},
    )
    assert reordered.status_code == 200
    moved = client.post(
        f"/api/courses/{course.id}/outline/actions", headers=reviewer_headers,
        json={"action": "move_lesson", "lesson_id": lessons[0].id, "target_chapter_id": target.id},
    )
    assert moved.status_code == 200
    db.expire_all()
    lesson = db.query(Lesson).filter_by(id=lessons[0].id).one()
    assert lesson.chapter_id == target.id
    assert lesson.content == "Content."
    assert lesson.source_refs_json == json.dumps(["source-1"])
    assert db.query(Quiz).filter_by(id=quiz.id, lesson_id=lesson.id).one()
    source_order = db.query(Lesson.order_index).filter(
        Lesson.chapter_id == source.id
    ).order_by(Lesson.order_index).all()
    target_order = db.query(Lesson.order_index).filter(
        Lesson.chapter_id == target.id
    ).order_by(Lesson.order_index).all()
    assert [row.order_index for row in source_order] == [0]
    assert [row.order_index for row in target_order] == [0, 1]
    assert source.is_human_modified is True
    assert target.is_human_modified is True


@pytest.mark.integration
def test_move_lesson_rejects_its_current_chapter(client, db, reviewer_headers):
    course, lessons = make_course_with_lessons(db)
    chapter = lessons[0].chapter
    chapter.status = "draft"
    db.commit()

    response = client.post(
        f"/api/courses/{course.id}/outline/actions",
        headers=reviewer_headers,
        json={
            "action": "move_lesson",
            "lesson_id": lessons[0].id,
            "target_chapter_id": chapter.id,
        },
    )

    assert response.status_code == 422


@pytest.mark.integration
def test_reorder_rejects_duplicate_ids(client, db, reviewer_headers):
    course, lessons = make_course_with_lessons(db)
    source = lessons[0].chapter
    source.status = "draft"
    target, _ = _make_draft_chapter(db, course.id, "Target", 1)

    chapters_response = client.post(
        f"/api/courses/{course.id}/outline/actions",
        headers=reviewer_headers,
        json={
            "action": "reorder_chapters",
            "ordered_ids": [source.id, target.id, target.id],
        },
    )
    lessons_response = client.post(
        f"/api/courses/{course.id}/outline/actions",
        headers=reviewer_headers,
        json={
            "action": "reorder_lessons",
            "chapter_id": source.id,
            "ordered_ids": [lessons[0].id, lessons[1].id, lessons[1].id],
        },
    )

    assert chapters_response.status_code == 422
    assert lessons_response.status_code == 422


@pytest.mark.integration
def test_delete_lesson_marks_parent_chapter_as_human_modified(client, db, reviewer_headers):
    course, _ = make_course_with_lessons(db)
    chapter, lesson = _make_draft_chapter(db, course.id)

    response = client.post(
        f"/api/courses/{course.id}/outline/actions",
        headers=reviewer_headers,
        json={"action": "delete_lesson", "lesson_id": lesson.id},
    )

    assert response.status_code == 200
    db.refresh(chapter)
    assert chapter.is_human_modified is True
    assert chapter.human_modified_at


@pytest.mark.integration
def test_merge_and_split_chapters_move_existing_lessons(client, db, reviewer_headers):
    course, lessons = make_course_with_lessons(db)
    source = lessons[0].chapter
    source.status = "draft"
    target, target_lesson = _make_draft_chapter(db, course.id, "Target", 1)
    merged = client.post(
        f"/api/courses/{course.id}/outline/actions", headers=reviewer_headers,
        json={"action": "merge_chapters", "chapter_id": source.id, "target_chapter_id": target.id},
    )
    assert merged.status_code == 200
    moved_ids = [item["id"] for item in merged.json()["chapters"][0]["lessons"]]
    assert set(moved_ids) == {target_lesson.id, lessons[0].id, lessons[1].id}

    split = client.post(
        f"/api/courses/{course.id}/outline/actions", headers=reviewer_headers,
        json={"action": "split_chapter", "chapter_id": target.id, "title": "Split",
              "lesson_ids": [lessons[1].id]},
    )
    assert split.status_code == 200
    assert [chapter["title"] for chapter in split.json()["chapters"]] == ["Target", "Split"]
    assert split.json()["chapters"][1]["lessons"][0]["id"] == lessons[1].id


@pytest.mark.integration
def test_split_inserts_new_chapter_immediately_after_source(client, db, reviewer_headers):
    course, lessons = make_course_with_lessons(db)
    source = lessons[0].chapter
    source.status = "draft"
    trailing, _ = _make_draft_chapter(db, course.id, "Trailing", 1)

    response = client.post(
        f"/api/courses/{course.id}/outline/actions",
        headers=reviewer_headers,
        json={
            "action": "split_chapter",
            "chapter_id": source.id,
            "title": "Split",
            "lesson_ids": [lessons[1].id],
        },
    )

    assert response.status_code == 200
    assert [chapter["title"] for chapter in response.json()["chapters"]] == [
        source.title,
        "Split",
        trailing.title,
    ]


@pytest.mark.integration
def test_delete_chapter_with_lessons_requires_explicit_choice(client, db, reviewer_headers):
    course, _ = make_course_with_lessons(db)
    chapter, lesson = _make_draft_chapter(db, course.id)
    quiz = Quiz(id=str(uuid.uuid4()), scope=QuizScope.LESSON, lesson_id=lesson.id, title="Generated")
    db.add(quiz)
    db.commit()
    lesson_id = lesson.id
    quiz_id = quiz.id
    rejected = client.post(
        f"/api/courses/{course.id}/outline/actions", headers=reviewer_headers,
        json={"action": "delete_chapter", "chapter_id": chapter.id},
    )
    assert rejected.status_code == 422
    confirmed = client.post(
        f"/api/courses/{course.id}/outline/actions", headers=reviewer_headers,
        json={"action": "delete_chapter", "chapter_id": chapter.id, "delete_lessons": True},
    )
    assert confirmed.status_code == 200
    assert db.query(Lesson).filter_by(id=lesson_id).first() is None
    assert db.query(Quiz).filter_by(id=quiz_id).first() is None


@pytest.mark.integration
@pytest.mark.parametrize("published_first", [True, False])
@pytest.mark.parametrize("action", ["move_lesson", "merge_chapters", "delete_chapter"])
def test_lessons_do_not_pass_between_published_and_draft_chapters(
    client, db, reviewer_headers, action, published_first
):
    """Students would lose lessons, or see unpublished ones, without the teacher noticing."""
    course, lessons = make_course_with_lessons(db)
    published = lessons[0].chapter
    draft, draft_lesson = _make_draft_chapter(db, course.id, order_index=1)
    source, target = (published, draft) if published_first else (draft, published)
    body = {"action": action, "chapter_id": source.id, "target_chapter_id": target.id,
            "lesson_id": lessons[0].id if published_first else draft_lesson.id}

    response = client.post(
        f"/api/courses/{course.id}/outline/actions", headers=reviewer_headers, json=body)

    assert response.status_code == 422
    assert "Publish the draft one first" in response.json()["error"]["message"]
    db.expire_all()
    assert (len(published.lessons), len(draft.lessons)) == (2, 1)


@pytest.mark.integration
def test_splitting_a_published_chapter_keeps_its_lessons_online(client, db, reviewer_headers):
    course, lessons = make_course_with_lessons(db)

    response = client.post(
        f"/api/courses/{course.id}/outline/actions", headers=reviewer_headers,
        json={"action": "split_chapter", "chapter_id": lessons[0].chapter_id,
              "lesson_ids": [lessons[1].id]})

    assert [chapter["status"] for chapter in response.json()["chapters"]] == ["published"] * 2


@pytest.mark.integration
def test_only_edits_to_drafts_need_a_confirmation_to_generate_the_outline(client, db, start):
    """Generating the outline again never touches the published chapters."""
    course, lessons = make_course_with_lessons(db)
    db.add(CourseDocument(id=str(uuid.uuid4()), course_id=course.id, filename="a.pdf",
                          status=DocumentStatus.READY))
    lessons[0].is_human_modified = lessons[0].chapter.is_human_modified = True
    db.commit()
    assert start(course).status_code == 202
