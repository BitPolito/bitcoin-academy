"""Chat API controller - RAG-backed Q&A endpoint."""
import asyncio
import json
import logging
from typing import AsyncGenerator, List

from fastapi import APIRouter, Depends, Path, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.errors import NotFoundError
from app.core.rate_limit import limiter
from app.db.session import get_db
from app.middleware.auth import CurrentUser, get_current_user
from app.services import chat_service, course_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["Chat"])

_HEARTBEAT_INTERVAL = 15.0  # seconds between keep-alive comments


# ---------------------------------------------------------------------------
# Request / Response schemas
# ---------------------------------------------------------------------------

class HistoryEntry(BaseModel):
    role: str = Field(..., pattern="^(user|assistant)$")
    content: str = Field(..., max_length=2000)


class ChatRequest(BaseModel):
    message: str = Field(
        ...,
        min_length=5,
        max_length=2000,
        description="Student question (min 5 characters)",
    )
    history: List[HistoryEntry] = Field(
        default_factory=list,
        max_length=10,
        description="Previous conversation turns (up to 10 messages)",
    )


class CitationOut(BaseModel):
    snippet: str
    score: float
    label: str = ""
    page: int = 0
    slide: int = 0
    section: str = ""
    doc_id: str = ""


class ChatResponse(BaseModel):
    answer: str
    citations: List[CitationOut]
    retrieval_used: bool


def _existing_course(
    course_id: str = Path(..., description="Course whose documents to search"),
    db: Session = Depends(get_db),
) -> str:
    """The id selects the vector workspace and the cached answers, so it must be a real one."""
    course = course_service.get_course(db, course_id)
    db.close()  # an answer can stream for minutes: do not hold a connection meanwhile
    if course is None:
        raise NotFoundError(resource="Course", identifier=course_id)
    return course_id


# ---------------------------------------------------------------------------
# Endpoint
# ---------------------------------------------------------------------------

@router.post(
    "/courses/{course_id}/chat",
    response_model=ChatResponse,
    summary="Ask a question about course materials",
    description=(
        "Retrieves relevant passages from the indexed course documents via the "
        "QVAC service and synthesises an answer. Requires a valid JWT. "
        "Falls back to a plain message when the QVAC service is unavailable."
    ),
)
@limiter.limit("20/minute")
async def chat(
    request: Request,
    body: ChatRequest,
    _current_user: CurrentUser = Depends(get_current_user),
    course_id: str = Depends(_existing_course),
) -> ChatResponse:
    history = [{"role": h.role, "content": h.content} for h in body.history]
    result = await chat_service.answer(question=body.message, course_id=course_id, history=history)
    return ChatResponse(
        answer=result.answer,
        citations=[
            CitationOut(
                snippet=c.snippet,
                score=c.score,
                label=c.label,
                page=c.page,
                slide=c.slide,
                section=c.section,
                doc_id=c.doc_id,
            )
            for c in result.citations
        ],
        retrieval_used=result.retrieval_used,
    )


@router.post(
    "/courses/{course_id}/chat/stream",
    summary="Stream a RAG answer token-by-token (SSE)",
    description=(
        "Same retrieval pipeline as /chat but returns a Server-Sent Events stream. "
        "Each event is 'data: <token>\\n\\n'. A final 'data: [CITATIONS]<json>\\n\\n' "
        "event delivers citation metadata after all tokens. Ends with 'data: [DONE]\\n\\n'. "
        "An answer that stops half way ends with an '[ERROR] <message>' frame and then [DONE]."
    ),
)
@limiter.limit("20/minute")
async def chat_stream(
    request: Request,
    body: ChatRequest,
    _current_user: CurrentUser = Depends(get_current_user),
    course_id: str = Depends(_existing_course),
) -> StreamingResponse:
    history = [{"role": h.role, "content": h.content} for h in body.history]

    async def event_generator() -> AsyncGenerator[str, None]:
        stream = chat_service.stream_answer(
            question=body.message, course_id=course_id, history=history
        )
        # Wait on one task across heartbeats: a timeout must not cancel the
        # step in progress, which would end the stream.
        pending: asyncio.Task | None = None
        try:
            while True:
                if pending is None:
                    pending = asyncio.ensure_future(anext(stream))
                done, _ = await asyncio.wait({pending}, timeout=_HEARTBEAT_INTERVAL)
                if not done:
                    yield ": keep-alive\n\n"
                    continue
                step, pending = pending, None
                try:
                    chunk = step.result()
                except StopAsyncIteration:
                    break
                if chunk.startswith("\x00CITATIONS\x00"):
                    citations_json = chunk[len("\x00CITATIONS\x00"):]
                    yield f"data: [CITATIONS]{citations_json}\n\n"
                else:
                    yield f"data: {json.dumps(chunk)}\n\n"
        except Exception:
            logger.exception("Chat stream failed for course %s", course_id)
            yield f"data: {json.dumps(chat_service.INTERRUPTED)}\n\n"
        finally:
            # Reached also when the client disconnects.
            if pending is not None:
                pending.cancel()
                await asyncio.wait({pending})
            await stream.aclose()
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
