"""Stops the work of a buffered endpoint when its client leaves."""
import asyncio
from collections.abc import Coroutine
from typing import Any, TypeVar

from fastapi import HTTPException, Request

T = TypeVar("T")


async def _disconnected(request: Request) -> None:
    # Not request.is_disconnected(): it never reports it behind BaseHTTPMiddleware.
    while (await request.receive())["type"] != "http.disconnect":
        pass


async def until_disconnect(request: Request, work: Coroutine[Any, Any, T]) -> T:
    """Await *work*, cancelling it if the client disconnects first.

    FastAPI does this for streaming responses only: a plain endpoint runs to the
    end for nobody, and keeps the model busy.
    """
    task = asyncio.ensure_future(work)
    disconnected = asyncio.ensure_future(_disconnected(request))
    try:
        await asyncio.wait({task, disconnected}, return_when=asyncio.FIRST_COMPLETED)
        if not task.done():
            raise HTTPException(status_code=499, detail="Client closed the request")
        return task.result()
    finally:
        task.cancel()
        disconnected.cancel()
