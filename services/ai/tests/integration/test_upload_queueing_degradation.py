"""Upload queueing degradation — no ARQ worker pool configured.

The README documents a real symptom: "Document stuck in processing forever —
Redis not running -> ARQ worker not started." The half of that covered here
is the code path the symptom depends on: when `request.app.state.arq_pool` is
absent, or present but no longer able to reach Redis, the endpoints must fall
back to running the job via FastAPI's in-process BackgroundTasks rather than
silently dropping the document.

This does not reproduce the full "stuck forever" scenario — that requires a
job sitting unconsumed in a real Redis queue, which is an infrastructure state
rather than a code path. What is testable, and what this file covers, is that
the fallback branch itself is correct: no arq_pool configured must still
result in the pipeline running, not in a document silently left in
`processing`.
"""
import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from arq.connections import ArqRedis

from app.db.models import Chapter, CourseDocument, Lesson, UserRole
from tests.conftest import make_course_with_lessons, make_user


def _auth_header(user) -> dict:
    from app.core.config import create_access_token
    role = getattr(user.role, "value", user.role)
    return {"Authorization": f"Bearer {create_access_token(user.id, user.email, role)}"}


@pytest.mark.integration
def test_upload_falls_back_to_in_process_pipeline_when_no_arq_pool_is_configured(client, db):
    """No arq_pool on app.state (the default in these tests, and the real
    state of a deployment before the ARQ worker connects) must still run the
    ingestion pipeline — via BackgroundTasks — rather than leaving the
    document parked in `processing` with nothing ever picking it up."""
    course, _ = make_course_with_lessons(db)
    user = make_user(db, UserRole.INSTRUCTOR)

    assert not hasattr(client.app.state, "arq_pool") or client.app.state.arq_pool is None, (
        "Test assumes no ARQ pool is configured; if this changes, the "
        "fallback branch below is no longer being exercised."
    )

    with patch("app.workers.pipeline.run") as mock_run:
        response = client.post(
            f"/api/courses/{course.id}/documents",
            files={"file": ("lecture.pdf", b"%PDF-1.4\nsome bytes", "application/pdf")},
            headers=_auth_header(user),
        )

    assert response.status_code == 201
    assert mock_run.called, (
        "Without an ARQ pool, the endpoint must fall back to "
        "background_tasks.add_task(pipeline.run, ...) — it did not run at all."
    )


@pytest.mark.integration
def test_upload_enqueues_via_arq_when_a_pool_is_configured(client, db):
    """The other side of the same branch: when arq_pool IS present, the job
    must be enqueued through it rather than run in-process — otherwise
    production deployments would silently stop using the queue."""
    course, _ = make_course_with_lessons(db)
    user = make_user(db, UserRole.INSTRUCTOR)

    fake_pool = AsyncMock()
    client.app.state.arq_pool = fake_pool
    try:
        with patch("app.workers.pipeline.run") as mock_run:
            response = client.post(
                f"/api/courses/{course.id}/documents",
                files={"file": ("lecture.pdf", b"%PDF-1.4\nsome bytes", "application/pdf")},
                headers=_auth_header(user),
            )
    finally:
        client.app.state.arq_pool = None

    assert response.status_code == 201
    fake_pool.enqueue_job.assert_called_once()
    assert fake_pool.enqueue_job.call_args[0][0] == "ingest_document"
    mock_run.assert_not_called()


# ---------------------------------------------------------------------------
# Redis was reachable at startup and failed later
# ---------------------------------------------------------------------------

def _upload(client, course, doc, headers):
    return client.post(
        f"/api/courses/{course.id}/documents",
        files={"file": ("lecture.pdf", b"%PDF-1.4\nsome bytes", "application/pdf")},
        headers=headers,
    )


def _post(path, **kwargs):
    return lambda client, course, doc, headers: client.post(
        path.format(course=course.id, doc=doc.id), headers=headers, **kwargs
    )


_retry = _post("/api/documents/{doc}/retry")


@pytest.mark.integration
@pytest.mark.parametrize(("send", "job"), [
    pytest.param(_upload, "app.workers.pipeline.run", id="upload"),
    pytest.param(_retry, "app.workers.pipeline.run", id="retry"),
    pytest.param(_post("/api/documents/{doc}/reindex"), "app.workers.pipeline.reindex_qvac", id="reindex"),
    pytest.param(_post("/api/courses/{course}/reindex"), "app.workers.pipeline.run", id="course-reindex"),
    pytest.param(_post("/api/courses/{course}/outline/generate", json={}),
                 "app.api.outline_api._run_outline_bg", id="outline"),
    pytest.param(_post("/api/courses/{course}/content/generate", json={}),
                 "app.api.content_api._run_content_bg", id="content"),
])
def test_job_runs_in_process_when_redis_fails_after_startup(
    client, db, tmp_path, monkeypatch, send, job
):
    """A pool that can no longer reach Redis must not fail the request and
    leave a document or a generation run queued with nothing to pick it up."""
    course, _ = make_course_with_lessons(db)
    user = make_user(db, UserRole.INSTRUCTOR)
    doc = CourseDocument(
        course_id=course.id, filename="notes.md", mime_type="text/markdown", size=1,
        status="error" if send is _retry else "ready",
    )
    chapter = Chapter(course_id=course.id, title="Draft", order_index=0, status="draft")
    db.add_all([doc, chapter])
    db.flush()
    db.add(Lesson(chapter_id=chapter.id, title="Draft", content="", order_index=0, status="draft"))
    db.commit()
    for module in ("app.workers.pipeline", "app.api.documents_api"):
        monkeypatch.setattr(f"{module}.UPLOADS_DIR", tmp_path)
    monkeypatch.setattr("app.workers.pipeline.QVAC_INGEST_DIR", tmp_path)
    (tmp_path / course.id).mkdir()
    (tmp_path / course.id / f"{doc.id}_notes.md").write_text("notes")
    (tmp_path / f"{doc.id}_contingency.jsonl").write_text("{}\n")
    # Nothing listens on port 1: the real client raises as it does in production
    monkeypatch.setattr(
        client.app.state, "arq_pool", ArqRedis(host="127.0.0.1", port=1), raising=False
    )

    with patch(job) as run_job:
        response = send(client, course, doc, _auth_header(user))

    assert response.status_code in (200, 201, 202), response.text
    run_job.assert_called_once()


@pytest.mark.integration
def test_job_is_not_run_twice_when_redis_accepted_it_but_the_reply_was_lost(client, db, monkeypatch):
    """arq returns None both when the connection drops during the write and when
    the job id already exists, so asking again with the same id settles it."""
    course, _ = make_course_with_lessons(db)
    user = make_user(db, UserRole.INSTRUCTOR)
    pool = AsyncMock()
    pool.enqueue_job.return_value = None
    monkeypatch.setattr(client.app.state, "arq_pool", pool, raising=False)

    with patch("app.workers.pipeline.run") as mock_run:
        response = _upload(client, course, None, _auth_header(user))

    assert response.status_code == 201
    first, second = pool.enqueue_job.call_args_list
    assert first == second and first.kwargs["_job_id"]
    mock_run.assert_not_called()


@pytest.mark.integration
@pytest.mark.parametrize("kind", ["outline", "content"])
def test_a_run_in_process_does_not_look_lost_once_redis_is_back(client, db, monkeypatch, kind):
    """close_lost_runs closes a run with no live job, and starting another one would overlap it."""
    course, _ = make_course_with_lessons(db)
    chapter = Chapter(course_id=course.id, title="Draft", order_index=0, status="draft")
    db.add_all([chapter, CourseDocument(
        course_id=course.id, filename="notes.md", mime_type="text/markdown", size=1, status="ready",
    )])
    db.flush()
    db.add(Lesson(chapter_id=chapter.id, title="Draft", content="", order_index=0, status="draft"))
    db.commit()
    redis = AsyncMock()
    redis.enqueue_job.side_effect = ConnectionError("refused")
    redis.psetex.side_effect = [ConnectionError("refused"), *[None] * 100]
    monkeypatch.setattr(client.app.state, "arq_pool", redis, raising=False)
    monkeypatch.setattr("app.workers.arq_worker.HEARTBEAT_SECONDS", 0.01)

    async def generate(**_kwargs):
        await asyncio.sleep(0.05)

    with patch(f"app.api.{kind}_api._run_{kind}_bg", generate):
        response = client.post(
            f"/api/courses/{course.id}/{kind}/generate",
            json={}, headers=_auth_header(make_user(db, UserRole.INSTRUCTOR)),
        )

    assert response.status_code == 202
    assert redis.psetex.await_count >= 2
    assert redis.psetex.await_args.args[0] == f"arq:in-progress:{response.json()['run_id']}"
