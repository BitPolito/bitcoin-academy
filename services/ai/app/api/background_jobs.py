"""Hands long jobs to the ARQ queue, or runs them in-process without one."""
import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any

from fastapi import BackgroundTasks, Request
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)


async def _run_marked(redis: Any, job_id: str, in_process: Callable[..., Awaitable[None]], **kwargs: Any) -> None:
    """Show the job as in progress in the queue, or its run looks lost once Redis is back."""
    from app.workers.arq_worker import heartbeat  # noqa: PLC0415 - reads REDIS_URL when imported

    beat = asyncio.create_task(heartbeat({"redis": redis, "job_id": job_id}))
    try:
        await in_process(**kwargs)
    finally:
        beat.cancel()


async def enqueue_or_run(
    request: Request,
    background_tasks: BackgroundTasks,
    job_name: str,
    in_process: Callable[..., Any],
    job_id: str | None = None,
    **kwargs: Any,
) -> None:
    """Enqueue job_name, or run in_process with the same arguments after the response.

    A generation run passes its id as job_id: generation_run_service looks for it
    in the queue to tell a live run from a lost one.
    """
    arq_pool = getattr(request.app.state, "arq_pool", None)
    if arq_pool is not None:
        queue_id = job_id or uuid.uuid4().hex
        try:
            # arq returns None when the connection drops during the write, which
            # may still have queued the job. A second call with the same id
            # queues it only if it is missing, so the job never runs twice.
            # shortcut: if Redis also fails that second call, a write it kept
            # can replay the job later; needs a claim in the database to close.
            if await arq_pool.enqueue_job(job_name, _job_id=queue_id, **kwargs) is None:
                await arq_pool.enqueue_job(job_name, _job_id=queue_id, **kwargs)
            return
        except (RedisError, OSError) as exc:
            logger.warning("Could not enqueue %s, running it in-process: %s", job_name, exc)
            if job_id is not None:
                in_process = partial(_run_marked, arq_pool, job_id, in_process)
    background_tasks.add_task(in_process, **kwargs)
