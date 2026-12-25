"""Who may read a course, and who may change it."""
from fastapi import Depends, Request
from sqlalchemy import or_
from sqlalchemy.orm import Query, Session

from app.core.config import TokenPayload
from app.core.errors import NotFoundError
from app.db.models import (
    Chapter,
    ChapterTest,
    Course,
    CourseDocument,
    GenerationRun,
    Lesson,
    Quiz,
    UserRole,
)
from app.db.session import get_db
from app.middleware.auth import AuthorizationError, get_current_user
from app.repositories.course_repo import readable_by


def is_reviewer(user: TokenPayload) -> bool:
    return user.role in (UserRole.ADMIN, UserRole.INSTRUCTOR)


def _active_course(
    db: Session,
    *,
    course_id: str | None = None,
    document_id: str | None = None,
    chapter_id: str | None = None,
    lesson_id: str | None = None,
    quiz_id: str | None = None,
    run_id: str | None = None,
) -> Query:
    """Find the course that one id belongs to. It is looked up, never taken from the caller."""
    query = db.query(Course.id).filter(Course.is_active == True)
    if course_id is not None:
        return query.filter(Course.id == course_id)
    if document_id is not None:
        return query.join(CourseDocument).filter(CourseDocument.id == document_id)
    if chapter_id is not None:
        return query.join(Chapter).filter(Chapter.id == chapter_id)
    if lesson_id is not None:
        return query.join(Chapter).join(Lesson).filter(Lesson.id == lesson_id)
    if run_id is not None:
        return query.join(GenerationRun).filter(GenerationRun.id == run_id)
    if quiz_id is not None:
        in_chapter = or_(
            Chapter.lessons.any(Lesson.quizzes.any(Quiz.id == quiz_id)),
            Chapter.chapter_tests.any(ChapterTest.quizzes.any(Quiz.id == quiz_id)),
        )
        own = db.query(Quiz.course_id).filter(Quiz.id == quiz_id, Quiz.course_id.is_not(None))
        return query.filter(or_(Course.id.in_(own), Course.chapters.any(in_chapter)))
    raise ValueError("One id is required to find the course")


def can_manage_course(db: Session, user: TokenPayload, **ids: str) -> bool:
    """Instructors and admins manage every course, other users only the active ones they own.

    Pass exactly one id.
    """
    if is_reviewer(user):
        return True
    return _active_course(db, **ids).filter(Course.owner_id == user.sub).first() is not None


def can_read_course(db: Session, user: TokenPayload, **ids: str) -> bool:
    """Instructors and admins read every active course, other users those they own or attend.

    Pass exactly one id. False for an unknown one.
    """
    query = _active_course(db, **ids)
    if not is_reviewer(user):
        query = query.filter(readable_by(user.sub))
    return query.first() is not None


def check_course_reader(db: Session, user: TokenPayload, **ids: str) -> None:
    """404 unless the user can read the course, so that an id reveals nothing about it."""
    if not can_read_course(db, user, **ids):
        [(name, value)] = ids.items()
        raise NotFoundError(name.removesuffix("_id").capitalize(), value)


def require_course_reader(
    request: Request,
    db: Session = Depends(get_db),
    current_user: TokenPayload = Depends(get_current_user),
) -> TokenPayload:
    """`check_course_reader` for the id in the URL, before the body is validated."""
    check_course_reader(db, current_user, **request.path_params)
    return current_user


def require_course_manager(
    request: Request,
    db: Session = Depends(get_db),
    current_user: TokenPayload = Depends(get_current_user),
) -> TokenPayload:
    """403 unless the user manages the course that the id in the URL belongs to.

    An unknown id is also a 403 for a user who is not a reviewer, so the check
    runs before the body is validated and before any 404.
    """
    # The student of an enrolment does not lead to a course.
    ids = {name: value for name, value in request.path_params.items() if name != "user_id"}
    if not can_manage_course(db, current_user, **ids):
        raise AuthorizationError("Only the course owner, an instructor or an admin can do this")
    return current_user
