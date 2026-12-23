"""Hands long jobs to the ARQ queue, or runs them in-process without one."""
import logging
import uuid
from collections.abc import Callable
from typing import Any

from fastapi import BackgroundTasks, Request
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)


async def enqueue_or_run(
    request: Request,
    background_tasks: BackgroundTasks,
    job_name: str,
    in_process: Callable[..., Any],
    **kwargs: Any,
) -> None:
    """Enqueue job_name, or run in_process with the same arguments after the response."""
    arq_pool = getattr(request.app.state, "arq_pool", None)
    if arq_pool is not None:
        job_id = uuid.uuid4().hex
        try:
            # arq returns None when the connection drops during the write, which
            # may still have queued the job. A second call with the same id
            # queues it only if it is missing, so the job never runs twice.
            # shortcut: if Redis also fails that second call, a write it kept
            # can replay the job later; needs a claim in the database to close.
            if await arq_pool.enqueue_job(job_name, _job_id=job_id, **kwargs) is None:
                await arq_pool.enqueue_job(job_name, _job_id=job_id, **kwargs)
            return
        except (RedisError, OSError) as exc:
            logger.warning("Could not enqueue %s, running it in-process: %s", job_name, exc)
    background_tasks.add_task(in_process, **kwargs)
