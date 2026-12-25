"""Status of outline and content generation runs, polled by the review page."""
import asyncio
import functools
import logging
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Optional

import httpx
from arq.connections import ArqRedis
from arq.jobs import Job, JobStatus
from redis.exceptions import RedisError
from sqlalchemy import ColumnElement
from sqlalchemy.orm import Session

from app.core.errors import ConflictError
from app.db.models import Course, GenerationRun, GenerationRunStatus
from app.services import qvac_router
from app.services.qvac_structured import LlmDisabledError

logger = logging.getLogger(__name__)

INTERRUPTED = "Generation was interrupted before it finished. Start it again."
UNFINISHED = (GenerationRunStatus.QUEUED, GenerationRunStatus.RUNNING)
SECOND_LOOK_SECONDS = 1


def failure_message(exc: BaseException) -> str:
    """What the reviewer reads when *exc* ended a run. The log has the exception itself."""
    if isinstance(exc, asyncio.CancelledError):
        return INTERRUPTED
    if isinstance(exc, LlmDisabledError):
        return "The language model is turned off on this server."
    if isinstance(exc, httpx.TimeoutException) and not isinstance(exc, httpx.ConnectTimeout):
        return "The model took too long to answer. Start it again."
    if isinstance(exc, httpx.TransportError):
        return "The model service is not reachable. Try again in a few minutes."
    if isinstance(exc, httpx.HTTPError) and qvac_router.models_not_ready(exc):
        return "The AI models are not ready yet. Try again in a few minutes."
    return "Something went wrong during the generation. Start it again."


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def update_run(
    run: GenerationRun,
    db: Session,
    status: str,
    stage: Optional[str] = None,
    error: Optional[str] = None,
) -> None:
    if status == GenerationRunStatus.ERROR:
        # Drop what the failed step left half-written: the commit below would keep it.
        db.rollback()
    if status == GenerationRunStatus.RUNNING:
        run.started_at = run.started_at or now_iso()
        run.finished_at = None
        run.error_message = None  # a retry starts clean
    run.status = status
    if stage is not None:
        run.stage = stage
    if error is not None:
        run.error_message = error
    if status in (GenerationRunStatus.DONE, GenerationRunStatus.ERROR):
        run.finished_at = now_iso()
    db.commit()


def ends_run(job: Callable[..., Awaitable[None]]) -> Callable[..., Awaitable[None]]:
    """Mark the run as failed when *job* raises, including when it is cancelled.

    The job queue cancels a job that exceeds its time limit or when the worker
    shuts down; without this the run would stay "running" forever.
    """

    @functools.wraps(job)
    async def wrapper(*, db: Session, run_id: str, **kwargs: Any) -> None:
        try:
            await job(db=db, run_id=run_id, **kwargs)
        except (Exception, asyncio.CancelledError) as exc:
            db.rollback()
            run = db.query(GenerationRun).filter(GenerationRun.id == run_id).first()
            if run is not None:
                update_run(run, db, GenerationRunStatus.ERROR, error=failure_message(exc))
            raise

    return wrapper


def fail_interrupted_runs(db: Session, *only: ColumnElement[bool]) -> int:
    """Close the unfinished runs, or those matching *only*. Returns how many.

    Without *only* it is for an API that runs jobs in its own process (no job
    queue): at startup none of its jobs can still be alive.
    """
    count = db.query(GenerationRun).filter(GenerationRun.status.in_(UNFINISHED), *only).update(
        {
            "status": GenerationRunStatus.ERROR,
            "error_message": INTERRUPTED,
            "finished_at": now_iso(),
        },
        synchronize_session=False,
    )
    db.commit()
    return count


async def _lost_runs(db: Session, queue: ArqRedis) -> set[str]:
    """Unfinished runs that no worker is executing or going to execute."""
    lost = set()
    for run_id, status in db.query(GenerationRun.id, GenerationRun.status).filter(
        GenerationRun.status.in_(UNFINISHED)
    ).all():
        job = await Job(run_id, queue).status()
        # A started job that is back in the queue lost its worker, and is not retried.
        waiting = status == GenerationRunStatus.QUEUED and job in (JobStatus.queued, JobStatus.deferred)
        if job != JobStatus.in_progress and not waiting:
            lost.add(run_id)
    return lost


async def close_lost_runs(db: Session, queue: Optional[ArqRedis]) -> None:
    """Close the runs whose worker died. The job id of a run is the run id."""
    if queue is None:
        return
    try:
        lost = await _lost_runs(db, queue)
        if lost:
            # A new run is saved a moment before its job is queued: look twice.
            await asyncio.sleep(SECOND_LOOK_SECONDS)
            lost &= await _lost_runs(db, queue)
    except (RedisError, OSError) as exc:
        logger.warning("Could not check the generation runs in the job queue: %s", exc)
        return
    if lost:
        fail_interrupted_runs(db, GenerationRun.id.in_(lost))


async def start_run(db: Session, run: GenerationRun, queue: Optional[ArqRedis]) -> None:
    """Save *run*, unless its course already has an unfinished one."""
    await close_lost_runs(db, queue)
    # The lock makes two requests at the same moment take turns. No await until it is
    # released: a second request waiting for it blocks this event loop.
    db.query(Course.id).filter(Course.id == run.course_id).with_for_update(key_share=True).one()
    if db.query(GenerationRun.id).filter(
        GenerationRun.course_id == run.course_id, GenerationRun.status.in_(UNFINISHED)
    ).first():
        db.rollback()
        raise ConflictError(
            "A generation is already running for this course. Wait until it ends, then start a new one."
        )
    db.add(run)
    db.commit()
    db.refresh(run)
