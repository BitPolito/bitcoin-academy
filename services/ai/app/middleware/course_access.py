"""Who may change a course: its owner, or an instructor/admin."""
from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.core.config import TokenPayload
from app.db.models import Chapter, Course, CourseDocument, Lesson, UserRole
from app.db.session import get_db
from app.middleware.auth import AuthorizationError, get_current_user


def can_manage_course(
    db: Session,
    user: TokenPayload,
    *,
    course_id: str | None = None,
    document_id: str | None = None,
    chapter_id: str | None = None,
    lesson_id: str | None = None,
) -> bool:
    """Instructors and admins manage every course, other users only the active ones they own.

    Pass exactly one id. The course is looked up from it, never taken from the caller.
    """
    if user.role in (UserRole.ADMIN, UserRole.INSTRUCTOR):
        return True

    query = db.query(Course.id).filter(Course.is_active == True, Course.owner_id == user.sub)
    if course_id is not None:
        query = query.filter(Course.id == course_id)
    elif document_id is not None:
        query = query.join(CourseDocument).filter(CourseDocument.id == document_id)
    elif chapter_id is not None:
        query = query.join(Chapter).filter(Chapter.id == chapter_id)
    elif lesson_id is not None:
        query = query.join(Chapter).join(Lesson).filter(Lesson.id == lesson_id)
    else:
        raise ValueError("One id is required to find the course")
    return query.first() is not None


def require_course_manager(
    request: Request,
    db: Session = Depends(get_db),
    current_user: TokenPayload = Depends(get_current_user),
) -> TokenPayload:
    """403 unless the user manages the course that the id in the URL belongs to.

    An unknown id is also a 403 for a user who is not a reviewer, so the check
    runs before the body is validated and before any 404.
    """
    if not can_manage_course(db, current_user, **request.path_params):
        raise AuthorizationError("Only the course owner, an instructor or an admin can do this")
    return current_user
