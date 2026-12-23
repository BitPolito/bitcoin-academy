"""Status of outline and content generation runs, polled by the review page."""
import asyncio
import functools
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Optional

from sqlalchemy.orm import Session

from app.db.models import GenerationRun, GenerationRunStatus

INTERRUPTED = "Generation was interrupted before it finished. Start it again."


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
                interrupted = isinstance(exc, asyncio.CancelledError)
                update_run(run, db, GenerationRunStatus.ERROR, error=INTERRUPTED if interrupted else str(exc))
            raise

    return wrapper


def fail_interrupted_runs(db: Session) -> int:
    """Close the runs a previous process left unfinished. Returns how many.

    Only for an API that runs jobs in its own process (no job queue): at startup
    none of its jobs can still be alive.
    """
    count = db.query(GenerationRun).filter(
        GenerationRun.status.in_([GenerationRunStatus.QUEUED, GenerationRunStatus.RUNNING])
    ).update(
        {
            "status": GenerationRunStatus.ERROR,
            "error_message": INTERRUPTED,
            "finished_at": now_iso(),
        },
        synchronize_session=False,
    )
    db.commit()
    return count
