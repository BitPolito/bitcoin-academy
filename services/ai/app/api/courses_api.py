"""Courses API controller - HTTP + error mapping with input validation."""
from typing import List
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Path, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.core.config import TokenPayload
from app.db.models import UserRole
from app.middleware.auth import AuthorizationError, CurrentUser, get_current_user, require_instructor
from app.services import course_service
from app.schemas.course_schemas import CourseSchema, LessonSchema
from app.schemas.pagination import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE, CursorPage, decode_cursor
from app.core.errors import NotFoundError, ValidationError_

router = APIRouter(prefix="/api", tags=["Courses"])


class CreateCourseBody(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=500)


class UpdateCourseBody(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=500)


class ReindexResponse(BaseModel):
    enqueued: int
    skipped: int


def _require_course_manager(db: Session, course_id: str, user: TokenPayload) -> None:
    """404 for an unknown course, 403 unless the user owns it or is a reviewer."""
    course = course_service.get_course(db, course_id)
    if course is None:
        raise NotFoundError(resource="Course", identifier=course_id)
    if user.role not in (UserRole.ADMIN, UserRole.INSTRUCTOR) and course.owner_id != user.sub:
        raise AuthorizationError("Only the course owner or a reviewer can change this course")


@router.post("/courses", response_model=CourseSchema, status_code=201)
def create_course(
    body: CreateCourseBody,
    db: Session = Depends(get_db),
    current_user: TokenPayload = Depends(get_current_user),
):
    """Create a new course workspace, owned by the current user."""
    return course_service.create_course(
        db, title=body.title, description=body.description, owner_id=current_user.sub
    )


@router.get("/courses", response_model=CursorPage[CourseSchema])
def get_courses(
    cursor: str | None = Query(default=None, max_length=512, description="Opaque page cursor"),
    limit: int = Query(
        default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE, description="Maximum page size"
    ),
    db: Session = Depends(get_db),
    _current_user: CurrentUser = Depends(get_current_user),
):
    """Get one stable, cursor-paginated page of courses."""
    try:
        after_id = decode_cursor(cursor, 1)[0] if cursor else None
    except ValueError as exc:
        raise ValidationError_(message=str(exc), details={"cursor": cursor}) from exc
    items, next_cursor = course_service.list_courses_page(
        db, after_id=after_id, limit=limit
    )
    return CursorPage(items=items, next_cursor=next_cursor, has_more=next_cursor is not None)


@router.get("/courses/{course_id}", response_model=CourseSchema)
def get_course(
    course_id: str = Path(..., min_length=1, max_length=36, description="Course UUID"),
    db: Session = Depends(get_db),
    _current_user: CurrentUser = Depends(get_current_user),
):
    """Get details of a specific course by UUID."""
    try:
        UUID(course_id)
    except ValueError:
        raise ValidationError_(
            message="Invalid course ID format. Expected UUID.",
            details={"course_id": course_id},
        )

    result = course_service.get_course(db, course_id)
    if result is None:
        raise NotFoundError(resource="Course", identifier=course_id)
    return result


@router.patch("/courses/{course_id}", response_model=CourseSchema)
def update_course(
    body: UpdateCourseBody,
    course_id: str = Path(..., min_length=1, max_length=36, description="Course UUID"),
    db: Session = Depends(get_db),
    current_user: TokenPayload = Depends(get_current_user),
):
    """Update course title and description. Owner, instructor or admin."""
    try:
        UUID(course_id)
    except ValueError:
        raise ValidationError_(
            message="Invalid course ID format. Expected UUID.",
            details={"course_id": course_id},
        )

    _require_course_manager(db, course_id, current_user)
    result = course_service.update_course(
        db, course_id=course_id, **body.model_dump(exclude_unset=True)
    )
    if result is None:
        raise NotFoundError(resource="Course", identifier=course_id)
    return result


@router.delete("/courses/{course_id}")
def delete_course(
    course_id: str = Path(..., min_length=1, max_length=36, description="Course UUID"),
    db: Session = Depends(get_db),
    current_user: TokenPayload = Depends(get_current_user),
):
    """Delete a course: documents (+ files, QVAC vectors, chunks), chapters,
    lessons, quizzes, attempts, generation runs, and progress. Certificates
    are revoked, not deleted, so verification stays honest. Owner, instructor or admin."""
    try:
        UUID(course_id)
    except ValueError:
        raise ValidationError_(
            message="Invalid course ID format. Expected UUID.",
            details={"course_id": course_id},
        )

    _require_course_manager(db, course_id, current_user)
    counts = course_service.delete_course(db, course_id)
    if counts is None:
        raise NotFoundError(resource="Course", identifier=course_id)
    return {"message": "Course deleted", "counts": counts}


@router.get("/courses/{course_id}/lessons", response_model=List[LessonSchema])
def get_course_lessons(
    course_id: str = Path(..., min_length=1, max_length=36, description="Course UUID"),
    db: Session = Depends(get_db),
    current_user = Depends(get_current_user),
):
    """Get all lessons for a specific course."""
    try:
        UUID(course_id)
    except ValueError:
        raise ValidationError_(
            message="Invalid course ID format. Expected UUID.",
            details={"course_id": course_id},
        )

    course = course_service.get_course(db, course_id)
    if course is None:
        raise NotFoundError(resource="Course", identifier=course_id)

    return course_service.get_course_lessons(
        db, course_id, published_only=current_user.role == UserRole.STUDENT
    )


@router.post("/courses/{course_id}/reindex", response_model=ReindexResponse)
async def reindex_course(
    request: Request,
    background_tasks: BackgroundTasks,
    course_id: str = Path(..., min_length=1, max_length=36, description="Course UUID"),
    db: Session = Depends(get_db),
    _current_user: CurrentUser = Depends(require_instructor),
) -> ReindexResponse:
    """Re-ingest all documents in a course (full parse → chunk → BM25 → QVAC).
    Instructor/admin only."""
    from app.services import document_service
    from app.workers import pipeline
    from app.workers.pipeline import UPLOADS_DIR

    try:
        UUID(course_id)
    except ValueError:
        raise ValidationError_(
            message="Invalid course ID format. Expected UUID.",
            details={"course_id": course_id},
        )

    documents = document_service.list_documents(db, course_id)
    arq_pool = getattr(request.app.state, "arq_pool", None)
    enqueued = 0
    skipped = 0

    for doc in documents:
        file_path = UPLOADS_DIR / course_id / f"{doc.id}_{doc.filename}"
        if not file_path.exists():
            skipped += 1
            continue
        document_service.reset_status(db, doc.id)
        if arq_pool is not None:
            await arq_pool.enqueue_job(
                "ingest_document",
                document_id=doc.id,
                course_id=course_id,
                filename=doc.filename,
                file_path=str(file_path),
                material_type=doc.document_type,
            )
        else:
            background_tasks.add_task(
                pipeline.run,
                document_id=doc.id,
                course_id=course_id,
                filename=doc.filename,
                file_path=str(file_path),
                material_type=doc.document_type,
            )
        enqueued += 1

    return ReindexResponse(enqueued=enqueued, skipped=skipped)


@router.get("/lessons/{lesson_id}", response_model=LessonSchema)
def get_lesson(
    lesson_id: str = Path(..., min_length=1, max_length=36, description="Lesson UUID"),
    db: Session = Depends(get_db),
    current_user = Depends(get_current_user),
):
    """Get details of a specific lesson by UUID."""
    try:
        UUID(lesson_id)
    except ValueError:
        raise ValidationError_(
            message="Invalid lesson ID format. Expected UUID.",
            details={"lesson_id": lesson_id},
        )

    result = course_service.get_lesson(db, lesson_id)
    if result is None:
        raise NotFoundError(resource="Lesson", identifier=lesson_id)
    if current_user.role == UserRole.STUDENT and result.status != "published":
        raise NotFoundError(resource="Lesson", identifier=lesson_id)
    return result
