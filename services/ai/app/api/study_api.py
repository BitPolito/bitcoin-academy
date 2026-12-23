"""Study API — action-aware RAG endpoints."""
import asyncio
import json
import logging
from typing import List

from fastapi import APIRouter, Depends, Path, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.core.disconnect import until_disconnect
from app.core.errors import ExternalServiceError, NotFoundError
from app.core.rate_limit import limiter
from app.db.session import get_db
from app.middleware.auth import CurrentUser, get_current_user
from app.schemas.study_schemas import (
    STUDY_ACTION_REGISTRY,
    ActionMetaOut,
    CitationOut,
    StudyActionsResponse,
    StudyDispatchRequest,
    StudyDispatchResponse,
)
from app.services import course_service, study_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["Study"])

# Keepalive interval for SSE streams: emit a comment line if no token arrives within
# this many seconds. Prevents nginx/CloudFlare from closing idle connections (default 60 s).
_SSE_KEEPALIVE_INTERVAL = 15.0


def existing_course(
    course_id: str = Path(..., description="Course whose documents to search"),
    db: Session = Depends(get_db),
) -> str:
    """Unknown courses answer 404: the id selects the vector workspace and the cached answers."""
    course = course_service.get_course(db, course_id)
    db.close()  # an answer can stream for minutes: do not hold a connection meanwhile
    if course is None:
        raise NotFoundError(resource="Course", identifier=course_id)
    return course_id


@router.post(
    "/courses/{course_id}/study",
    response_model=StudyDispatchResponse,
    responses={503: {"description": "Course search or answer generation unavailable, timed out, or failed"}},
    summary="Run a study action on course material",
    description=(
        "Retrieves relevant passages and applies the requested study action "
        "(explain, summarize, retrieve, open_questions, quiz, oral, derive, compare). "
        "An empty search returns 200 with no citations. Retrieval or generation "
        "failure returns 503 with an error code and message."
    ),
)
@limiter.limit("20/minute")
async def study(
    request: Request,
    body: StudyDispatchRequest,
    _current_user: CurrentUser = Depends(get_current_user),
    course_id: str = Depends(existing_course),
) -> StudyDispatchResponse:
    result = await until_disconnect(request, study_service.dispatch(
        question=body.query,
        course_id=course_id,
        action=body.action,
        rag_only=body.rag_only,
    ))
    return StudyDispatchResponse(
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
        action=body.action.value,
    )


@router.post(
    "/courses/{course_id}/study/stream",
    summary="Stream a study action on course material (SSE)",
    description=(
        "Same as POST /study but returns a Server-Sent Events stream.\n"
        "Tokens are emitted as 'data: <json-string>\\n\\n'.\n"
        "After the last token, a citations sentinel is emitted:\n"
        "  'data: \"\\x00CITATIONS\\x00<json-array>\"\\n\\n'\n"
        "followed by 'data: [DONE]\\n\\n'.\n"
        "Retrieval failure, or generation failure before any output, emits a "
        "'[ERROR] <message>' frame and then [DONE], without answer tokens or citations.\n"
        "Generation interrupted after partial output emits an [ERROR] frame and "
        "then [DONE]; the partial answer is not cached.\n"
        "SSE comment lines (': keepalive') are sent every 15 s during retrieval to\n"
        "prevent proxy timeouts. RETRIEVE has no generation step and is buffered "
        "internally; every other action, including QUIZ and ORAL, streams token by token."
    ),
)
@limiter.limit("20/minute")
async def study_stream(
    request: Request,
    body: StudyDispatchRequest,
    _current_user: CurrentUser = Depends(get_current_user),
    course_id: str = Depends(existing_course),
) -> StreamingResponse:
    async def _event_generator():
        # Drive the async generator manually so we can interleave keepalive comments
        # when no token arrives within _SSE_KEEPALIVE_INTERVAL seconds.
        # This prevents nginx/CloudFlare from closing the connection during the
        # retrieval phase (which can take 20-40 s on limited hardware).
        gen = study_service.stream_dispatch(
            question=body.query,
            course_id=course_id,
            action=body.action,
            rag_only=body.rag_only,
        )
        # The next-token task is created once and awaited across keepalive ticks.
        # We must NOT wrap gen.__anext__() in asyncio.wait_for: a timeout there
        # cancels the in-flight step, which finishes the async generator and
        # ends the stream empty — exactly on the slow retrievals the keepalive
        # exists to cover. Instead we poll the same pending task with a timeout.
        pending: "asyncio.Future | None" = None
        try:
            while True:
                if pending is None:
                    pending = asyncio.ensure_future(gen.__anext__())
                done, _ = await asyncio.wait(
                    {pending}, timeout=_SSE_KEEPALIVE_INTERVAL
                )
                if not done:
                    # No token yet — send SSE comment to keep the connection alive.
                    # Browsers and SSE clients silently ignore comment lines.
                    yield ": keepalive\n\n"
                    continue
                try:
                    chunk = pending.result()
                except StopAsyncIteration:
                    break
                finally:
                    pending = None
                yield f"data: {_sse_encode(chunk)}\n\n"
        except ExternalServiceError as exc:
            yield f"data: {_sse_encode('[ERROR] ' + exc.message)}\n\n"
        except Exception:
            logger.exception("Study stream failed for course %s", course_id)
            yield f"data: {_sse_encode('[ERROR] The answer could not be completed. Please retry.')}\n\n"
        finally:
            if pending is not None:
                pending.cancel()
                # Not `await pending`: when the client leaves, this task is cancelled
                # again, which would cancel pending too, before it closes its connection.
                await asyncio.wait({pending})
            await gen.aclose()
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        _event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",   # disable nginx proxy buffering
        },
    )


def _sse_encode(value: str) -> str:
    return json.dumps(value)


@router.get(
    "/study/actions",
    response_model=StudyActionsResponse,
    summary="List available study actions",
    description="Returns the full STUDY_ACTION_REGISTRY — useful for dynamic frontend rendering.",
)
def list_study_actions() -> StudyActionsResponse:
    actions: List[ActionMetaOut] = [
        ActionMetaOut(
            action=action.value,
            name=meta.name,
            description=meta.description,
            retrieval_required=meta.retrieval_required,
            generation_required=meta.generation_required,
            output_type=meta.output_type,
            source_grounding_required=meta.source_grounding_required,
            example_query=meta.example_query,
        )
        for action, meta in STUDY_ACTION_REGISTRY.items()
    ]
    return StudyActionsResponse(actions=actions)
