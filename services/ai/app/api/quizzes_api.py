"""Quizzes API — generate, list, and evaluate quizzes.

Course-level quizzes (ad-hoc, generated from a free-text topic) share the same
DB-backed generation/persistence path as lesson quizzes (course builder, see
lesson_service.py) via quiz_generation.py. The web app does not call the
course-level endpoints: its study-page quiz is streamed text (study_api.py).
Every attempt submitted here is persisted for analytics and for the
episodic-memory pipeline planned in docs/agent-memory-plan.md.
"""
import uuid
from datetime import datetime, timezone
from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, Path, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.core.errors import NotFoundError, ValidationError_
from app.core.rate_limit import limiter
from app.db.models import (
    AttemptAnswer,
    Chapter,
    ChapterTest,
    Lesson,
    OptionChoice,
    Question,
    Quiz,
    QuizAttempt,
    QuizScope,
)
from app.db.session import get_db
from app.core.config import TokenPayload
from app.middleware.auth import CurrentUser, get_current_user
from app.middleware.course_access import can_manage_course, require_course_reader
from app.schemas.study_schemas import MIN_STUDY_QUERY_LENGTH
from app.services import quiz_generation

router = APIRouter(prefix="/api", tags=["Quizzes"])


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------

class GenerateQuizRequest(BaseModel):
    query: str = Field(
        ..., min_length=MIN_STUDY_QUERY_LENGTH, max_length=500, description="Topic to quiz on"
    )


class QuizSummary(BaseModel):
    id: str
    title: Optional[str]
    scope: str
    passing_score: int
    question_count: int


class StudentOptionOut(BaseModel):
    """Options as seen by a student before submitting an attempt — no is_correct."""
    id: str
    label: str


class StudentQuestionOut(BaseModel):
    id: str
    prompt: str
    qtype: str
    order_index: int
    options: List[StudentOptionOut]


class QuizDetail(BaseModel):
    id: str
    title: Optional[str]
    scope: str
    passing_score: int
    questions: List[StudentQuestionOut]


class SubmitAnswersRequest(BaseModel):
    answers: Dict[str, str] = Field(..., min_length=1)  # question_id → option_id


class AnswerCorrection(BaseModel):
    question_id: str
    correct_option_id: Optional[str]
    selected_option_id: Optional[str]
    is_correct: bool


class QuizAttemptResult(BaseModel):
    attempt_id: str
    score_pct: int
    passed: bool
    correct_count: int
    total_count: int
    corrections: List[AnswerCorrection]


class QuizAttemptSummary(BaseModel):
    attempt_id: str
    quiz_id: str
    quiz_title: Optional[str]
    score_pct: Optional[int]
    passed: Optional[bool]
    finished_at: Optional[str]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def require_visible_quiz(
    db: Session, quiz: Optional[Quiz], user: TokenPayload, resource: str, identifier: str
) -> Quiz:
    """404 unless the quiz may be shown to a user who can read its course.

    Users who cannot manage the course see the quizzes of published lessons in
    published chapters, and the tests of published chapters. Course quizzes have
    no draft state.
    """
    if quiz is not None:
        chapters = [test.chapter for test in quiz.chapter_tests]
        statuses = []
        if quiz.lesson is not None:
            chapters.append(quiz.lesson.chapter)
            statuses.append(quiz.lesson.status)
        statuses += [chapter.status for chapter in chapters]
        if all(status == "published" for status in statuses) or any(
            can_manage_course(db, user, course_id=chapter.course_id) for chapter in chapters
        ):
            return quiz
    raise NotFoundError(resource, identifier)


def _to_student_detail(quiz: Quiz, questions: List[Question], db: Session) -> QuizDetail:
    out_questions = []
    for q in questions:
        opts = (
            db.query(OptionChoice)
            .filter(OptionChoice.question_id == q.id)
            .all()
        )
        out_questions.append(
            StudentQuestionOut(
                id=q.id,
                prompt=q.prompt,
                qtype=q.qtype,
                order_index=q.order_index,
                options=[StudentOptionOut(id=o.id, label=o.label) for o in opts],
            )
        )
    return QuizDetail(
        id=quiz.id,
        title=quiz.title,
        scope=quiz.scope,
        passing_score=quiz.passing_score,
        questions=out_questions,
    )


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.post(
    "/courses/{course_id}/quizzes/generate",
    summary="Generate a quiz from course material",
    status_code=status.HTTP_201_CREATED,
)
@limiter.limit("10/minute")
async def generate_quiz(
    request: Request,
    body: GenerateQuizRequest,
    course_id: str = Path(..., description="Course to generate quiz from"),
    _current_user: CurrentUser = Depends(require_course_reader),
    db: Session = Depends(get_db),
) -> JSONResponse:
    from app.schemas.study_schemas import StudyAction  # noqa: PLC0415
    from app.services import study_service  # noqa: PLC0415

    # Retrieval-only: no LLM call for the sources themselves. Quiz generation
    # below goes through the plan -> generate -> critique -> repair harness
    # (quiz_harness.run), a bounded multi-call loop of up to 4*N+1 calls (17
    # for the default N=4 target count) rather than a single /generate_json
    # call — see docs/quiz-agent-harness-design.md.
    result = await study_service.dispatch(
        question=body.query,
        course_id=course_id,
        action=StudyAction.RETRIEVE,
        use_cache=False,  # a cache hit has no evidence_pack to build the quiz from
    )

    if result.evidence_pack is None or not result.evidence_pack.chunks:
        raise ValidationError_(
            "No source material found for this topic in the course. Try a broader query."
        )

    context_items = [
        {"label": c.anchor.doc_name, "text": passage, "chunk_id": c.chunk_id}
        for c, passage in zip(result.evidence_pack.chunks, result.evidence_pack.deduped_passages)
    ]

    quiz_data = await quiz_generation.generate_quiz_questions(body.query, context_items)
    if not quiz_data or not quiz_data.get("questions"):
        raise ValidationError_(
            "Could not generate quiz questions from the course material. Try a more specific topic."
        )

    quiz = quiz_generation.persist_quiz(
        db,
        quiz_data["questions"],
        scope=QuizScope.COURSE,
        title=f"Quiz: {body.query[:60]}",
        course_id=course_id,
    )

    # persist_quiz returns None when handed an empty question list. That is
    # already ruled out above, but relying on it silently turns a future change
    # in quiz_generation into an AttributeError on quiz.id.
    if quiz is None:
        raise ValidationError_(
            "Could not persist the generated quiz. Try a more specific topic."
        )

    questions = (
        db.query(Question)
        .filter(Question.quiz_id == quiz.id)
        .order_by(Question.order_index)
        .all()
    )
    response_body = _to_student_detail(quiz, questions, db).model_dump()
    response_body["trace"] = quiz_data.get("trace")
    return JSONResponse(status_code=status.HTTP_201_CREATED, content=response_body)


@router.get(
    "/courses/{course_id}/quizzes",
    summary="List generated quizzes for a course",
)
def list_quizzes(
    course_id: str = Path(..., description="Course ID"),
    _current_user: CurrentUser = Depends(require_course_reader),
    db: Session = Depends(get_db),
) -> JSONResponse:
    quizzes = (
        db.query(Quiz)
        .filter(Quiz.scope == QuizScope.COURSE, Quiz.course_id == course_id)
        .order_by(Quiz.created_at.desc())
        .all()
    )
    summaries = [
        QuizSummary(
            id=q.id,
            title=q.title,
            scope=q.scope,
            passing_score=q.passing_score,
            question_count=db.query(Question).filter(Question.quiz_id == q.id).count(),
        ).model_dump()
        for q in quizzes
    ]
    return JSONResponse(status_code=status.HTTP_200_OK, content=summaries)


@router.get(
    "/lessons/{lesson_id}/quiz",
    response_model=QuizDetail,
    summary="Get the current quiz of a lesson (without correct answers)",
)
def get_lesson_quiz(
    lesson_id: str = Path(..., min_length=1, max_length=36),
    current_user: TokenPayload = Depends(require_course_reader),
    db: Session = Depends(get_db),
) -> QuizDetail:
    # An attempted quiz is kept next to its replacement: the newest is current.
    newest = (
        db.query(Quiz)
        .filter(Quiz.lesson_id == lesson_id, Quiz.scope == QuizScope.LESSON)
        .order_by(Quiz.created_at.desc())
        .first()
    )
    quiz = require_visible_quiz(db, newest, current_user, "Quiz for lesson", lesson_id)
    questions = (
        db.query(Question)
        .filter(Question.quiz_id == quiz.id)
        .order_by(Question.order_index)
        .all()
    )
    return _to_student_detail(quiz, questions, db)


@router.get(
    "/quizzes/{quiz_id}",
    summary="Get quiz questions (without correct answers)",
)
def get_quiz(
    quiz_id: str = Path(..., description="Quiz ID"),
    current_user: TokenPayload = Depends(require_course_reader),
    db: Session = Depends(get_db),
) -> JSONResponse:
    quiz = require_visible_quiz(
        db, db.query(Quiz).filter(Quiz.id == quiz_id).first(), current_user, "Quiz", quiz_id
    )

    questions = (
        db.query(Question)
        .filter(Question.quiz_id == quiz.id)
        .order_by(Question.order_index)
        .all()
    )
    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=_to_student_detail(quiz, questions, db).model_dump(),
    )


@router.post(
    "/quizzes/{quiz_id}/attempts",
    summary="Submit quiz answers, persist the attempt, and receive score + corrections",
)
def submit_quiz(
    body: SubmitAnswersRequest,
    quiz_id: str = Path(..., description="Quiz ID"),
    current_user: TokenPayload = Depends(require_course_reader),
    db: Session = Depends(get_db),
) -> JSONResponse:
    # The corrections contain the answers, so a hidden quiz cannot be attempted.
    quiz = require_visible_quiz(
        db, db.query(Quiz).filter(Quiz.id == quiz_id).first(), current_user, "Quiz", quiz_id
    )

    questions = db.query(Question).filter(Question.quiz_id == quiz.id).all()
    total = len(questions)

    attempt = QuizAttempt(
        id=str(uuid.uuid4()),
        quiz_id=quiz.id,
        user_id=current_user.sub,
        started_at=datetime.now(timezone.utc).isoformat(),
        finished_at=datetime.now(timezone.utc).isoformat(),
    )
    db.add(attempt)
    db.flush()

    correct_count = 0
    corrections: List[AnswerCorrection] = []

    for question in questions:
        options = db.query(OptionChoice).filter(OptionChoice.question_id == question.id).all()
        correct_option = next((o for o in options if o.is_correct), None)
        selected_id = body.answers.get(question.id)
        selected_option = next((o for o in options if o.id == selected_id), None)

        is_correct = bool(
            selected_option is not None
            and correct_option is not None
            and selected_option.id == correct_option.id
        )
        if is_correct:
            correct_count += 1

        db.add(AttemptAnswer(
            attempt_id=attempt.id,
            question_id=question.id,
            selected_id=selected_option.id if selected_option else None,
            is_correct=is_correct,
        ))
        corrections.append(AnswerCorrection(
            question_id=question.id,
            correct_option_id=correct_option.id if correct_option else None,
            selected_option_id=selected_option.id if selected_option else None,
            is_correct=is_correct,
        ))

    score_pct = round(correct_count / total * 100) if total > 0 else 0
    passed = score_pct >= quiz.passing_score
    attempt.score_pct = score_pct
    attempt.passed = passed
    db.commit()

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content=QuizAttemptResult(
            attempt_id=attempt.id,
            score_pct=score_pct,
            passed=passed,
            correct_count=correct_count,
            total_count=total,
            corrections=corrections,
        ).model_dump(),
    )


@router.get(
    "/users/me/quiz-attempts",
    summary="List the current user's quiz attempts, optionally filtered by course",
)
def list_my_attempts(
    course_id: Optional[str] = None,
    current_user: TokenPayload = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> JSONResponse:
    q = (
        db.query(QuizAttempt, Quiz)
        .join(Quiz, QuizAttempt.quiz_id == Quiz.id)
        .filter(QuizAttempt.user_id == current_user.sub)
    )
    if course_id is not None:
        # Lesson and chapter-test quizzes are linked through their parent tree,
        # rather than the direct course_id used by ad-hoc course quizzes.
        q = q.filter(or_(
            Quiz.course_id == course_id,
            Quiz.lesson.has(Lesson.chapter.has(Chapter.course_id == course_id)),
            Quiz.chapter_tests.any(
                ChapterTest.chapter.has(Chapter.course_id == course_id)
            ),
        ))

    rows = q.order_by(QuizAttempt.finished_at.desc()).all()
    items = [
        QuizAttemptSummary(
            attempt_id=attempt.id,
            quiz_id=quiz.id,
            quiz_title=quiz.title,
            score_pct=attempt.score_pct,
            passed=attempt.passed,
            finished_at=attempt.finished_at,
        ).model_dump()
        for attempt, quiz in rows
    ]
    return JSONResponse(status_code=status.HTTP_200_OK, content=items)
