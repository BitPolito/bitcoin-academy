"""Feedback API — student thumbs-up/down ratings for RAG answers (Q8)."""
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, Path, Request
from pydantic import BaseModel, Field

from app.core.rate_limit import limiter
from app.db.models import AnswerFeedback
from app.db.session import get_db_context
from app.core.config import TokenPayload
from app.middleware.auth import get_current_user

router = APIRouter(prefix="/api", tags=["Feedback"])


class FeedbackRequest(BaseModel):
    session_id: str = Field(..., max_length=128)
    question: str = Field(..., max_length=2000)
    answer: str = Field(..., max_length=10000)
    rating: int = Field(..., description="1 = helpful, -1 = not helpful")
    comment: Optional[str] = Field(default=None, max_length=1000)
    turn_id: Optional[str] = Field(
        default=None,
        max_length=36,
        description=(
            "Id of the persisted study_turn this feedback is about (issue #136), "
            "when the answer came from a study session. Not verified against the "
            "caller's own sessions here — an invalid/foreign id is stored as-is "
            "(FK is ON DELETE SET NULL) since feedback is additive signal, not an "
            "authorization-sensitive read."
        ),
    )

    model_config = {"json_schema_extra": {"example": {"session_id": "abc123", "question": "What is UTXO?", "answer": "A UTXO is...", "rating": 1}}}


class FeedbackResponse(BaseModel):
    id: str
    status: str = "recorded"


@router.post(
    "/courses/{course_id}/chat/feedback",
    response_model=FeedbackResponse,
    summary="Submit feedback on a RAG answer",
)
@limiter.limit("30/minute")
async def submit_feedback(
    request: Request,
    body: FeedbackRequest,
    course_id: str = Path(...),
    _current_user: TokenPayload = Depends(get_current_user),
) -> FeedbackResponse:
    if body.rating not in (1, -1):
        from fastapi import HTTPException  # noqa: PLC0415
        raise HTTPException(status_code=422, detail="rating must be 1 or -1")

    with get_db_context() as db:
        verified_turn_id: Optional[str] = None
        if body.turn_id:
            from app.models.study_session import StudySession, StudyTurn  # noqa: PLC0415

            owned_turn = (
                db.query(StudyTurn.id)
                .join(StudySession, StudyTurn.session_id == StudySession.id)
                .filter(
                    StudyTurn.id == body.turn_id,
                    StudySession.user_id == _current_user.sub,
                    StudySession.course_id == course_id,
                )
                .first()
            )
            if owned_turn is not None:
                verified_turn_id = body.turn_id

        record = AnswerFeedback(
            id=str(uuid.uuid4()),
            session_id=body.session_id,
            course_id=course_id,
            question=body.question,
            answer=body.answer,
            rating=body.rating,
            comment=body.comment,
            turn_id=verified_turn_id,
        )
        db.add(record)
        db.commit()
        return FeedbackResponse(id=record.id)
