"""Outline and content generation runs that go wrong, or meet human edits.

Whatever happens, a run must end (the review page polls it until it does) and
must not cost the reviewer the course they already had.
"""
import asyncio
import json
import threading
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from arq.jobs import JobStatus
from arq.worker import Worker
from fastapi import FastAPI
from sqlalchemy.orm import Session

from app.db.models import (
    Chapter,
    ChapterTest,
    ChunkParent,
    Course,
    CourseDocument,
    DocumentStatus,
    GenerationRun,
    GenerationRunStatus,
    Lesson,
    Question,
    Quiz,
    Section,
)
from app.schemas.outline_schemas import OutlineActionBody
from app.services import generation_run_service, lesson_service, outline_service
from app.services.outline_edit_service import apply_action
from app.services.qvac_structured import LlmDisabledError, StructuredGenerationError
from app.workers import arq_worker

pytestmark = pytest.mark.usefixtures("enforce_foreign_keys")


@pytest.fixture
def course(db) -> Course:
    """One published chapter, one draft chapter with a written lesson, one ready document."""
    course = Course(id="c", title="Course", section=Section(title="S"))
    db.add(course)
    db.flush()
    db.add_all([
        Chapter(id="live", course_id="c", title="Live", order_index=0, status="published"),
        Chapter(id="draft", course_id="c", title="Draft", order_index=1, status="draft"),
        CourseDocument(id="doc", course_id="c", filename="notes.pdf", size=1, status=DocumentStatus.READY,
                       section_tree_json=json.dumps([_section("One", "p1"), _section("Two", "p2")])),
        ChunkParent(id="p1", doc_id="doc", course_id="c", text="Bitcoin blocks hold transactions."),
        ChunkParent(id="p2", doc_id="doc", course_id="c", text="Bitcoin miners order transactions."),
    ])
    db.flush()
    db.add_all([
        Lesson(id=f"l{n}", chapter_id="draft", title=f"Lesson {n}", content="", order_index=n - 1,
               status="draft", source_refs_json=json.dumps([f"p{n}"]))
        for n in (1, 2)
    ])
    db.add(GenerationRun(id="run", course_id="c", doc_ids_json='["doc"]'))
    db.commit()
    return course


def _section(title: str, chunk_id: str) -> dict:
    return {"title": title, "level": 1, "parent_chunk_ids": [chunk_id], "children": []}


def _topic(title: str) -> dict:
    return {"lessons": [{"title": title, "key_concepts": ["k"], "difficulty": "beginner"}]}


def _outline(*titles: str, topic: int = 0) -> dict:
    return {"chapters": [
        {"title": title, "description": "", "lessons": [
            {"title": f"{title} lesson", "description": "", "objectives": ["o"], "candidate_indices": [topic]}
        ]} for title in titles
    ]}


async def _generate_outline(db, *answers, doc_ids=("doc",)) -> GenerationRun:
    """Run outline generation with the model's answers (or errors) in call order."""
    with patch("app.services.outline_service.generate_json", AsyncMock(side_effect=answers)):
        await outline_service.generate_outline(course_id="c", doc_ids=list(doc_ids), db=db, run_id="run")
    db.expire_all()
    return db.get(GenerationRun, "run")


def _chapters(db) -> list[tuple[int, str]]:
    return [(ch.order_index, ch.title)
            for ch in db.query(Chapter).filter_by(course_id="c").order_by(Chapter.order_index)]


BEFORE = [(0, "Live"), (1, "Draft")]


# ---------------------------------------------------------------------------
# Outline
# ---------------------------------------------------------------------------

async def test_new_outline_replaces_drafts_and_follows_published_chapters(db, course):
    db.add(ChapterTest(chapter_id="draft", title="Test"))
    db.commit()

    run = await _generate_outline(db, _topic("A"), _topic("B"), _outline("First", "Second"))

    assert (run.status, run.error_message) == (GenerationRunStatus.DONE, None)
    assert _chapters(db) == [(0, "Live"), (1, "First"), (2, "Second")]


async def test_one_unreadable_section_does_not_lose_the_others(db, course):
    run = await _generate_outline(
        db, StructuredGenerationError("bad JSON"), _topic("B"), _outline("Only"))

    assert run.status == GenerationRunStatus.DONE
    lesson = db.query(Lesson).filter_by(title="Only lesson").one()
    assert json.loads(lesson.source_refs_json) == ["p2"]


async def test_lessons_on_topics_that_do_not_exist_are_left_out(db, course):
    good, lost = _outline("Good")["chapters"][0], _outline("Lost", topic=2)["chapters"][0]
    good["lessons"].append({**lost["lessons"][0], "title": "No sources", "candidate_indices": [-1, 2]})

    run = await _generate_outline(db, _topic("A"), _topic("B"), {"chapters": [lost, good]})

    assert run.status == GenerationRunStatus.DONE
    assert _chapters(db) == [(0, "Live"), (1, "Good")]
    chapter = db.query(Chapter).filter_by(title="Good").one()
    assert [ls.title for ls in db.query(Lesson).filter_by(chapter_id=chapter.id)] == ["Good lesson"]


@pytest.mark.parametrize("answers", [
    pytest.param([LlmDisabledError("off")], id="model off while reading documents"),
    pytest.param([httpx.ConnectError("refused")], id="service down while reading documents"),
    pytest.param([_topic("A"), _topic("B"), LlmDisabledError("off")], id="model off while grouping"),
    pytest.param([_topic("A"), _topic("B"), StructuredGenerationError("bad JSON")], id="bad JSON while grouping"),
    pytest.param([_topic("A"), _topic("B"), httpx.ConnectError("refused")], id="service down while grouping"),
    pytest.param([_topic("A"), _topic("B"), {"chapters": []}], id="no chapters"),
    pytest.param([_topic("A"), _topic("B"), _outline("Lost", topic=2)], id="no lesson with sources"),
    pytest.param([_topic("A"), _topic("B"), {"chapters": [
        *_outline("Ok")["chapters"], {"lessons": _outline("Untitled")["chapters"][0]["lessons"]},
    ]}], id="second chapter without a title"),
])
async def test_a_failed_outline_run_ends_and_keeps_the_previous_outline(db, course, answers):
    run = await _generate_outline(db, *answers)

    assert run.status == GenerationRunStatus.ERROR
    assert run.error_message and run.finished_at
    assert _chapters(db) == BEFORE
    assert db.query(Lesson).count() == 2


async def test_a_database_error_while_saving_ends_the_run(db, course):
    """A failed flush leaves the session unusable until it is rolled back."""
    unsaveable = _outline("Bad")
    unsaveable["chapters"][0]["title"] = None

    run = await _generate_outline(db, _topic("A"), _topic("B"), unsaveable)

    assert run.status == GenerationRunStatus.ERROR
    assert _chapters(db) == BEFORE


async def test_a_cancelled_outline_run_is_not_left_running(db, course):
    """The job queue cancels a job that exceeds its time limit."""
    with pytest.raises(asyncio.CancelledError):
        await _generate_outline(db, asyncio.CancelledError())

    run = db.get(GenerationRun, "run")
    assert run.status == GenerationRunStatus.ERROR
    assert run.finished_at


async def test_a_retried_run_drops_the_error_of_the_first_attempt(db, course):
    with pytest.raises(asyncio.CancelledError):
        await _generate_outline(db, asyncio.CancelledError())

    run = await _generate_outline(db, _topic("A"), _topic("B"), _outline("New"))

    assert (run.status, run.error_message) == (GenerationRunStatus.DONE, None)


async def test_edits_made_while_the_outline_is_generated_are_kept(db, course):
    def rename_meanwhile(*_args, **_kwargs):
        apply_action(db, "c", OutlineActionBody(action="rename_lesson", lesson_id="l1", title="By hand"))
        return _topic("A")

    answers = iter([rename_meanwhile, lambda *a, **k: _topic("B"), lambda *a, **k: _outline("New")])
    with patch("app.services.outline_service.generate_json",
               AsyncMock(side_effect=lambda *a, **k: next(answers)(*a, **k))):
        await outline_service.generate_outline(course_id="c", doc_ids=["doc"], db=db, run_id="run")

    db.expire_all()
    assert db.get(GenerationRun, "run").status == GenerationRunStatus.ERROR
    assert _chapters(db) == BEFORE
    assert db.get(Lesson, "l1").title == "By hand"


async def test_a_document_that_the_model_leaves_out_is_reported(db, course):
    db.add(CourseDocument(id="doc2", course_id="c", filename="lost.pdf", size=1, status=DocumentStatus.READY,
                          section_tree_json=json.dumps([_section("Three", "p2")])))
    db.commit()
    answer = {"chapters": [*_outline("Good")["chapters"], *_outline("Lost", topic=3)["chapters"]]}

    run = await _generate_outline(
        db, _topic("A"), _topic("B"), _topic("C"), answer, doc_ids=("doc", "doc2"))

    assert run.status == GenerationRunStatus.DONE
    assert "lost.pdf" in run.error_message
    assert "notes.pdf" not in run.error_message


async def test_documents_beyond_the_topic_limit_are_reported(db, course):
    db.add(CourseDocument(id="doc2", course_id="c", filename="late.pdf", size=1, status=DocumentStatus.READY,
                          section_tree_json=json.dumps([_section("Three", "p2")])))
    db.commit()

    with patch.object(outline_service, "MAX_CANDIDATES_TOTAL", 2):
        run = await _generate_outline(
            db, _topic("A"), _topic("B"), _topic("C"), _outline("New"), doc_ids=("doc", "doc2"))

    assert run.status == GenerationRunStatus.DONE
    assert "late.pdf" in run.error_message
    assert "notes.pdf" not in run.error_message


async def test_a_second_run_replaces_the_first_instead_of_adding_to_it(db, course):
    await _generate_outline(db, _topic("A"), _topic("B"), _outline("First"))
    await _generate_outline(db, _topic("A"), _topic("B"), _outline("Second"))
    assert _chapters(db) == [(0, "Live"), (1, "Second")]


# ---------------------------------------------------------------------------
# Runs lost with the process that ran them
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("queue_url, statuses", [
    (None, {"run": "error", "active": "error", "old": "done"}),
    ("redis://queue", {"run": "queued", "active": "running", "old": "done"}),
])
async def test_restarting_the_api_closes_the_runs_it_was_executing(db, course, monkeypatch, queue_url, statuses):
    """With a job queue the runs belong to the worker, which may still be busy."""
    from app import main

    db.add_all([
        GenerationRun(id="active", course_id="c", doc_ids_json="[]", status=GenerationRunStatus.RUNNING),
        GenerationRun(id="old", course_id="c", doc_ids_json="[]", status=GenerationRunStatus.DONE),
    ])
    db.add_all([
        CourseDocument(id="interrupted", course_id="c", filename="a.pdf", status="processing"),
        CourseDocument(id="complete", course_id="c", filename="b.pdf", status="ready"),
    ])
    db.commit()
    monkeypatch.setattr(main, "init_db", lambda: None)
    monkeypatch.setattr("app.db.session.SessionLocal", lambda: Session(db.get_bind()))
    monkeypatch.setattr("arq.connections.create_pool", AsyncMock())
    monkeypatch.delenv("REDIS_URL", raising=False)
    if queue_url:
        monkeypatch.setenv("REDIS_URL", queue_url)

    async with main.lifespan(FastAPI()):
        pass

    db.expire_all()
    assert {run.id: run.status for run in db.query(GenerationRun)} == statuses

    interrupted = db.get(CourseDocument, "interrupted")
    assert interrupted.status == ("processing" if queue_url else "error")
    if not queue_url:
        assert interrupted.processing_stage == "error"
        assert "Reindex" in interrupted.error_message
    assert db.get(CourseDocument, "complete").status == "ready"


async def test_worker_waits_through_qvac_connection_failure_and_loading(monkeypatch):
    from app.workers import arq_worker

    get = AsyncMock(side_effect=[
        httpx.ConnectError("starting"),
        httpx.Response(503),
        httpx.Response(200),
    ])
    client = AsyncMock()
    client.__aenter__.return_value.get = get
    monkeypatch.setattr(arq_worker.httpx, "AsyncClient", lambda **kwargs: client)
    sleep = AsyncMock()
    monkeypatch.setattr(arq_worker.asyncio, "sleep", sleep)

    await arq_worker.WorkerSettings.on_startup({})

    assert get.await_count == 3
    assert sleep.await_count == 2


@pytest.fixture
def queue(monkeypatch):
    """What the job queue answers about the job "run", one entry per look."""
    answers: list = []

    class FakeJob:
        def __init__(self, job_id, _queue):
            assert job_id == "run"

        async def status(self):
            answer = answers.pop(0) if len(answers) > 1 else answers[0]
            if isinstance(answer, Exception):
                raise answer
            return answer

    monkeypatch.setattr(generation_run_service, "Job", FakeJob)
    monkeypatch.setattr(generation_run_service, "SECOND_LOOK_SECONDS", 0)
    return answers


@pytest.mark.parametrize("status, answers, closed", [
    pytest.param("running", [JobStatus.in_progress], False, id="worker busy"),
    pytest.param("running", [JobStatus.queued], True, id="worker died, queue wants to retry"),
    pytest.param("running", [JobStatus.complete], True, id="queue gave up on the job"),
    pytest.param("running", [JobStatus.not_found], True, id="queue lost the job while running"),
    pytest.param("queued", [JobStatus.queued], False, id="waiting for a worker"),
    pytest.param("queued", [JobStatus.in_progress], False, id="just picked up"),
    pytest.param("queued", [JobStatus.not_found], True, id="never reached the queue"),
    pytest.param("queued", [JobStatus.not_found, JobStatus.queued], False, id="saved just before it is queued"),
    pytest.param("running", [ConnectionError("redis down")], False, id="queue unreachable"),
    pytest.param("done", [JobStatus.complete], False, id="already finished"),
])
async def test_only_runs_without_a_live_job_are_closed(db, course, queue, status, answers, closed):
    db.get(GenerationRun, "run").status = status
    db.commit()
    queue.extend(answers)

    await generation_run_service.close_lost_runs(db, object())

    db.expire_all()
    run = db.get(GenerationRun, "run")
    assert run.status == ("error" if closed else status)
    assert bool(run.error_message and run.finished_at) is closed


async def test_a_run_that_finishes_during_the_check_keeps_its_result(db, course, monkeypatch):
    monkeypatch.setattr(generation_run_service, "SECOND_LOOK_SECONDS", 0)
    db.get(GenerationRun, "run").status = "running"
    db.commit()

    class FinishingJob:
        def __init__(self, *_args):
            pass

        async def status(self):
            generation_run_service.update_run(db.get(GenerationRun, "run"), db, GenerationRunStatus.DONE)
            return JobStatus.complete

    monkeypatch.setattr(generation_run_service, "Job", FinishingJob)
    await generation_run_service.close_lost_runs(db, object())

    assert db.get(GenerationRun, "run").status == GenerationRunStatus.DONE


async def test_the_queue_sees_a_job_as_running_only_while_its_worker_lives(monkeypatch):
    """The mark must be short-lived, renewed during the job, and stop with it."""
    monkeypatch.setattr(arq_worker, "HEARTBEAT_SECONDS", 0.01)
    redis = AsyncMock()
    redis.psetex.side_effect = [ConnectionError("blip"), *[None] * 1000]  # one failure must not end it
    ctx = {"redis": redis, "job_id": "run"}

    await arq_worker.WorkerSettings.on_job_start(ctx)
    await asyncio.sleep(0.1)
    await arq_worker.WorkerSettings.on_job_end(ctx)
    beats = redis.psetex.await_count
    await asyncio.sleep(0.05)

    assert beats > 2
    assert redis.psetex.await_count == beats
    key, milliseconds, _ = redis.psetex.await_args.args
    assert key == "arq:in-progress:run"
    assert milliseconds <= 120_000


@pytest.fixture
def worker() -> Worker:
    return Worker(functions=arq_worker.WorkerSettings.functions, job_timeout=arq_worker.WorkerSettings.job_timeout,
                  redis_pool=AsyncMock(), handle_signals=False)


def _time_limit(worker: Worker, job: str) -> float:
    return worker.functions[job].timeout_s or worker.job_timeout_s


def test_a_whole_course_fits_in_the_time_limit(worker):
    """On a CPU a lesson takes minutes; one model call alone may wait for five."""
    sixty_lessons = 60 * 15 * 60
    assert _time_limit(worker, "generate_course_content") > sixty_lessons
    assert _time_limit(worker, "generate_course_outline") > sixty_lessons


@pytest.mark.parametrize("job", ["ingest_document", "reindex_document_qvac"])
def test_a_document_can_wait_behind_the_others_of_a_reindexed_course(worker, job):
    hundred_books = 100 * 60 * 60
    assert _time_limit(worker, job) > hundred_books


async def test_a_reindexed_library_leaves_threads_and_places_to_a_generation(monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(arq_worker.pipeline, "run", lambda **_: release.wait(5))
    documents = [asyncio.ensure_future(arq_worker.ingest_document({}, f"d{n}", "c1", "a.pdf", "a.pdf"))
                 for n in range(40)]  # more than the default threads of any host (32)
    await asyncio.sleep(0.05)
    try:
        await asyncio.wait_for(asyncio.to_thread(lambda: None), timeout=1)
    finally:
        release.set()
        await asyncio.gather(*documents)
    assert arq_worker.WorkerSettings.max_jobs > len(documents)


def test_the_queue_does_not_restart_a_closed_run(worker):
    """The reviewer may already have started another one."""
    assert worker.functions["generate_course_outline"].max_tries == 1
    assert worker.functions["generate_course_content"].max_tries == 1


# ---------------------------------------------------------------------------
# Lesson content
# ---------------------------------------------------------------------------

_CONTENT = {"content": "Blocks hold transactions [ref_1].", "objectives": ["o"], "glossary": [],
            "self_check": ["Why?", "How?"]}
_PASS = {"faithful": True, "issues": []}
_NO_QUIZ = {"questions": [], "trace": {}}


async def _generate_content(db, *answers, side_effect=None, quiz=_NO_QUIZ, lesson_ids=None) -> GenerationRun:
    with patch("app.services.lesson_service.generate_json", AsyncMock(side_effect=side_effect or answers)), \
         patch("app.services.quiz_generation.quiz_harness.run", AsyncMock(return_value=quiz)):
        await lesson_service.generate_course_content(course_id="c", db=db, run_id="run", lesson_ids=lesson_ids)
    db.expire_all()
    return db.get(GenerationRun, "run")


async def test_one_lesson_the_model_cannot_write_does_not_stop_the_others(db, course):
    run = await _generate_content(db, StructuredGenerationError("bad JSON"), _CONTENT, _PASS)

    assert run.status == GenerationRunStatus.DONE
    assert (db.get(Lesson, "l1").status, db.get(Lesson, "l1").content) == ("needs_review", "")
    assert db.get(Lesson, "l2").status == "published"


async def test_a_run_names_the_lessons_left_without_a_quiz(db, course):
    question = {"prompt": "Q?", "correct_key": "A", "concept_tag": "t", "difficulty": "beginner",
                "options": [{"key": key, "text": key} for key in "ABCD"]}
    run = await _generate_content(db, _CONTENT, _PASS, lesson_ids=["l1"])
    assert run.status == GenerationRunStatus.DONE
    assert db.get(Lesson, "l1").title in run.error_message

    run = await _generate_content(
        db, _CONTENT, _PASS, lesson_ids=["l1"], quiz={"questions": [question], "trace": {}}
    )
    assert run.status == GenerationRunStatus.DONE
    assert run.error_message is None


async def test_an_empty_answer_from_the_model_needs_review(db, course):
    await _generate_content(db, {**_CONTENT, "content": "  "}, lesson_ids=["l1"])
    assert (db.get(Lesson, "l1").status, db.get(Lesson, "l1").content) == ("needs_review", "")


@pytest.mark.parametrize("error", [LlmDisabledError("off"), httpx.ConnectError("refused")])
async def test_a_failed_content_run_ends_and_keeps_finished_lessons(db, course, error):
    run = await _generate_content(db, _CONTENT, _PASS, error)

    assert run.status == GenerationRunStatus.ERROR
    assert run.error_message and run.finished_at
    assert "Blocks hold transactions" in db.get(Lesson, "l1").content
    assert db.get(Lesson, "l2").content == ""


@pytest.mark.parametrize("error, message", [
    (httpx.ConnectError("All connection attempts failed"), "not reachable"),
    (httpx.ConnectTimeout("connect timed out"), "not reachable"),
    (httpx.ReadTimeout("read timed out"), "took too long"),
    (httpx.HTTPStatusError(
        "http://qvac:3001 answered 503", request=httpx.Request("POST", "http://qvac:3001"),
        response=httpx.Response(503, json={"code": "MODELS_NOT_READY"}),
    ), "not ready yet"),
    (LlmDisabledError("QVAC_LLM_ENABLED=false"), "turned off"),
    (RuntimeError("list index out of range"), "Something went wrong"),
])
async def test_a_failed_run_says_why_in_plain_words(db, course, caplog, error, message):
    for generate, answers in (
        (_generate_content, [error]),
        (_generate_outline, [error]),
        (_generate_outline, [_topic("A"), _topic("B"), error]),
    ):
        caplog.clear()
        run = await generate(db, *answers)
        assert run.status == GenerationRunStatus.ERROR
        assert message in run.error_message
        assert str(error) not in run.error_message
        assert str(error) in caplog.text


async def test_a_content_run_without_lessons_reports_it(db, course):
    run = await _generate_content(db, lesson_ids=["missing"])
    assert run.status == GenerationRunStatus.ERROR


async def test_a_cancelled_content_run_is_not_left_running(db, course):
    with pytest.raises(asyncio.CancelledError):
        await _generate_content(db, asyncio.CancelledError())
    assert db.get(GenerationRun, "run").status == GenerationRunStatus.ERROR


async def test_a_lesson_deleted_during_the_run_does_not_stop_the_others(db, course):
    """Regenerating the outline, or a reviewer, can delete lessons meanwhile."""
    def delete_next_lesson(*_args, **_kwargs):
        apply_action(db, "c", OutlineActionBody(action="delete_lesson", lesson_id="l2"))
        return _CONTENT

    answers = iter([delete_next_lesson, lambda *a, **k: _PASS])
    with patch("app.services.lesson_service.generate_json",
               AsyncMock(side_effect=lambda *a, **k: next(answers)(*a, **k))), \
         patch("app.services.quiz_generation.quiz_harness.run", AsyncMock(return_value=_NO_QUIZ)):
        await lesson_service.generate_course_content(course_id="c", db=db, run_id="run")

    db.expire_all()
    assert db.get(GenerationRun, "run").status == GenerationRunStatus.DONE
    assert db.get(Lesson, "l1").status == "published"


async def test_a_malformed_quiz_leaves_the_lesson_without_half_a_quiz(db, course):
    question = {"prompt": "Q?", "correct_key": "A", "options": [{"key": "A", "text": "x"}, {"key": "B"}]}

    run = await _generate_content(db, _CONTENT, _PASS, _CONTENT, _PASS, quiz={"questions": [question]})

    assert run.status == GenerationRunStatus.DONE
    assert db.get(Lesson, "l1").status == "published"
    assert (db.query(Quiz).count(), db.query(Question).count()) == (0, 0)


async def test_course_wide_generation_keeps_a_lesson_edited_by_hand(db, course):
    lesson = db.get(Lesson, "l1")
    lesson.content = "By hand"
    lesson.content_hash = lesson_service.compute_content_hash(lesson)
    db.commit()
    apply_action(db, "c", OutlineActionBody(action="rename_lesson", lesson_id="l1", title="New title"))

    await _generate_content(db, _CONTENT, _PASS)

    assert db.get(Lesson, "l1").content == "By hand"
    assert "Blocks hold transactions" in db.get(Lesson, "l2").content


@pytest.mark.parametrize("edited_during_the_run", [False, True])
async def test_a_named_lesson_is_replaced_unless_edited_during_the_run(db, course, edited_during_the_run):
    def edit(lesson_id):
        apply_action(db, "c", OutlineActionBody(action="rename_lesson", lesson_id=lesson_id, title="By hand"))
        lesson = db.get(Lesson, lesson_id)
        lesson.content = "By hand"
        lesson.content_hash = lesson_service.compute_content_hash(lesson)
        db.commit()
        # The new title changes the hash, so the cache alone would not protect the text.
        apply_action(db, "c", OutlineActionBody(action="rename_lesson", lesson_id=lesson_id, title="Again"))

    def answer(prompt, schema, **_kwargs):
        if edited_during_the_run and db.get(Lesson, "l2").content != "By hand":
            edit("l2")
        return _PASS if "faithful" in schema["properties"] else _CONTENT

    if not edited_during_the_run:
        edit("l2")
    await _generate_content(db, side_effect=answer, lesson_ids=["l1", "l2"])

    assert "Blocks hold transactions" in db.get(Lesson, "l1").content
    assert (db.get(Lesson, "l2").content == "By hand") is edited_during_the_run


async def test_a_renamed_lesson_without_content_is_still_generated(db, course):
    apply_action(db, "c", OutlineActionBody(action="rename_lesson", lesson_id="l1", title="New title"))
    await _generate_content(db, _CONTENT, _PASS, _CONTENT, _PASS)
    assert "Blocks hold transactions" in db.get(Lesson, "l1").content


async def test_an_edit_saved_while_the_lesson_is_written_wins(db, course):
    def edit_meanwhile(*_args, **_kwargs):
        apply_action(db, "c", OutlineActionBody(action="rename_lesson", lesson_id="l1", title="By hand"))
        db.get(Lesson, "l1").content = "By hand"
        db.commit()
        return _CONTENT

    answers = iter([edit_meanwhile, lambda *a, **k: _PASS])
    with patch("app.services.lesson_service.generate_json",
               AsyncMock(side_effect=lambda *a, **k: next(answers)(*a, **k))), \
         patch("app.services.quiz_generation.quiz_harness.run", AsyncMock(return_value=_NO_QUIZ)):
        await lesson_service.generate_course_content(course_id="c", db=db, run_id="run", lesson_ids=["l1"])

    db.expire_all()
    assert db.get(Lesson, "l1").content == "By hand"


def _reviewer(db) -> Session:
    """The session of another request, as in the API."""
    return Session(db.get_bind(), autoflush=False)


async def test_an_edit_and_a_rename_before_the_lesson_is_reached_are_kept(db, course):
    def edit_next_lesson(*_args, **_kwargs):
        with _reviewer(db) as session:
            session.get(Lesson, "l2").content = "By hand"
            session.commit()
            apply_action(session, "c", OutlineActionBody(action="rename_lesson", lesson_id="l2", title="New"))
        return _CONTENT

    answers = iter([edit_next_lesson, lambda *a, **k: _PASS, lambda *a, **k: _CONTENT, lambda *a, **k: _PASS])
    await _generate_content(db, side_effect=lambda *a, **k: next(answers)(*a, **k))

    assert db.get(Lesson, "l2").content == "By hand"


async def test_a_lesson_approved_while_the_model_fails_stays_approved(db, course):
    def approve_then_fail(*_args, **_kwargs):
        with _reviewer(db) as session:
            lesson = session.get(Lesson, "l1")
            lesson.content, lesson.status = "By hand", "published"
            session.commit()
        raise StructuredGenerationError("not JSON")

    await _generate_content(db, side_effect=approve_then_fail, lesson_ids=["l1"])

    lesson = db.get(Lesson, "l1")
    assert (lesson.content, lesson.status) == ("By hand", "published")


@pytest.mark.parametrize("deleted_during", ["content", "quiz"])
async def test_the_lesson_being_written_can_be_deleted(db, course, deleted_during):
    def delete_current():
        with _reviewer(db) as session:
            if session.get(Lesson, "l1"):
                apply_action(session, "c", OutlineActionBody(action="delete_lesson", lesson_id="l1"))

    calls = 0

    def answer(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1 and deleted_during == "content":
            delete_current()
            raise StructuredGenerationError("not JSON")
        is_content = calls % 2 == (0 if deleted_during == "content" else 1)
        return _CONTENT if is_content else _PASS

    async def quiz(*_args, **_kwargs):
        delete_current()
        return {"questions": [{"prompt": "Q?", "correct_key": "A", "options": [
            {"key": "A", "text": "x"}, {"key": "B", "text": "y"}]}], "trace": {}}

    with patch("app.services.lesson_service.generate_json", AsyncMock(side_effect=answer)), \
         patch("app.services.quiz_generation.quiz_harness.run",
               quiz if deleted_during == "quiz" else AsyncMock(return_value=_NO_QUIZ)):
        await lesson_service.generate_course_content(course_id="c", db=db, run_id="run")

    db.expire_all()
    assert db.get(GenerationRun, "run").status == GenerationRunStatus.DONE
    assert "Blocks hold transactions" in db.get(Lesson, "l2").content
