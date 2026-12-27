"""ARQ worker — job definitions and WorkerSettings for document ingestion."""
import asyncio
import logging
import os

import httpx
from arq import func
from arq.connections import RedisSettings
from arq.constants import in_progress_key_prefix
from redis.exceptions import RedisError

from app.core.config import settings
from app.workers import pipeline

logger = logging.getLogger(__name__)

HEARTBEAT_SECONDS = 30
# On a CPU a whole course takes hours to generate, and a document waits for all those before it.
# Each model call has its own time limit.
JOB_TIMEOUT_SECONDS = 7 * 24 * 60 * 60
# Each document at work holds a thread while the model service indexes the one before it.
# The others wait without one, so that a generation still finds the threads it needs.
_documents_at_work = asyncio.Semaphore(3)


async def ingest_document(
    ctx,
    document_id: str,
    course_id: str,
    filename: str,
    file_path: str,
    material_type: str = "lecture",
) -> None:
    """ARQ job: parse → chunk → JSONL → QVAC. max_tries 2."""
    async with _documents_at_work:
        await asyncio.to_thread(
            pipeline.run,
            document_id=document_id,
            course_id=course_id,
            filename=filename,
            file_path=file_path,
            material_type=material_type,
        )


async def reindex_document_qvac(ctx, document_id: str, course_id: str) -> None:
    """ARQ job: retry QVAC ingest for a document with indexing_status=qvac_pending or qvac_failed."""
    async with _documents_at_work:
        await asyncio.to_thread(
            pipeline.reindex_qvac,
            document_id=document_id,
            course_id=course_id,
        )


async def generate_course_outline(
    ctx, course_id: str, doc_ids: list, run_id: str
) -> None:
    """ARQ job: map-reduce pipeline that generates draft Chapter/Lesson rows."""
    from app.db.session import get_db_context
    from app.services import outline_service

    with get_db_context() as db:
        await outline_service.generate_outline(
            course_id=course_id,
            doc_ids=doc_ids,
            db=db,
            run_id=run_id,
        )


async def generate_course_content(
    ctx, course_id: str, run_id: str, lesson_ids: list | None = None
) -> None:
    """ARQ job: generate content for draft lessons in a course.

    lesson_ids: when given, only regenerate those lessons (bypasses cache) —
    the "regenerate this lesson" action from the review UI. Otherwise
    processes every draft lesson in the course.
    """
    from app.db.session import get_db_context
    from app.services import lesson_service

    with get_db_context() as db:
        await lesson_service.generate_course_content(
            course_id=course_id,
            db=db,
            run_id=run_id,
            lesson_ids=lesson_ids,
        )


async def heartbeat(ctx) -> None:
    """Keep the queue's "in progress" mark of a job alive only while its process is.

    ARQ sets the mark once, for longer than the longest time limit, so the job of
    a killed worker would look busy until then.
    """
    failing = False
    while True:
        try:
            await ctx["redis"].psetex(
                in_progress_key_prefix + ctx["job_id"], int(4 * HEARTBEAT_SECONDS * 1000), b"1"
            )
            failing = False
        except (RedisError, OSError) as exc:
            if not failing:
                logger.warning("Heartbeat of job %s failed: %s", ctx["job_id"], exc)
            failing = True
        # After an outage the mark must be back before close_lost_runs looks twice.
        await asyncio.sleep(min(HEARTBEAT_SECONDS, 0.5) if failing else HEARTBEAT_SECONDS)


async def _start_heartbeat(ctx) -> None:
    ctx["heartbeat"] = asyncio.create_task(heartbeat(ctx))


async def _stop_heartbeat(ctx) -> None:
    ctx["heartbeat"].cancel()


async def wait_for_qvac(ctx) -> None:
    """Keep jobs queued while QVAC downloads and loads its models."""
    url = f"{settings.QVAC_SERVICE_URL.rstrip('/')}/health"
    logger.info("Waiting for QVAC models before consuming jobs")
    async with httpx.AsyncClient(timeout=5.0) as client:
        while True:
            try:
                response = await client.get(url)
                if response.status_code == 200:
                    return
            except httpx.RequestError:
                pass
            await asyncio.sleep(5)


class WorkerSettings:
    on_startup = wait_for_qvac
    functions = [
        ingest_document,
        reindex_document_qvac,
        # A run ends with its worker (generation_run_service): retrying its job
        # could overlap with the run started in its place.
        func(generate_course_outline, max_tries=1),
        func(generate_course_content, max_tries=1),
    ]
    on_job_start = _start_heartbeat
    on_job_end = _stop_heartbeat
    redis_settings = RedisSettings.from_dsn(os.getenv("REDIS_URL", "redis://localhost:6379/0"))
    job_timeout = JOB_TIMEOUT_SECONDS
    max_tries = 2
    # A waiting document costs little: it must not take the place of another course's generation,
    # nor stay in the queue until it expires.
    max_jobs = 100
    retry_delay = 30
