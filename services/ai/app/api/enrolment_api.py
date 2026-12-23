"""Enrolment API controller - who can enrol in a course, its link and its students."""
from fastapi import APIRouter, Depends, Path, Request
from sqlalchemy.orm import Session

from app.core.config import TokenPayload
from app.core.errors import NotFoundError
from app.core.rate_limit import limiter
from app.db.models import Course
from app.db.session import get_db
from app.middleware.auth import get_current_user
from app.middleware.course_access import can_read_course, require_course_manager
from app.schemas.course_schemas import CourseSchema
from app.schemas.enrolment_schemas import (
    CourseInvitationSchema,
    EnrolmentSettingsSchema,
    UpdateAccessBody,
)
from app.services import course_service, enrolment_service

router = APIRouter(prefix="/api", tags=["Enrolment"])

_COURSE_ID = Path(min_length=1, max_length=36, description="Course UUID")
_CODE = Path(min_length=1, max_length=64, description="Code of the course link")
# `limit` counts each URL apart, so every guessed code would start from zero.
_limit_guesses = limiter.shared_limit("20/minute", scope="join")


def managed_course(
    course_id: str = _COURSE_ID,
    db: Session = Depends(get_db),
    _current_user: TokenPayload = Depends(require_course_manager),
) -> Course:
    course = course_service.get_course(db, course_id)
    if course is None:
        raise NotFoundError("Course", course_id)
    return course


def _linked_course(db: Session, code: str) -> Course:
    """The same answer for a wrong code, a replaced one and the one of a private course.

    Not a dependency: the rate limit counts only the requests that reach the endpoint.
    """
    course = enrolment_service.get_course_by_link(db, code)
    if course is None:
        raise NotFoundError("Course link")
    return course


@router.get("/courses/{course_id}/enrolment", response_model=EnrolmentSettingsSchema)
def get_enrolment(course: Course = Depends(managed_course), db: Session = Depends(get_db)):
    """Who can enrol, the code of the link and the enrolled students. Owner, instructor or admin."""
    return enrolment_service.get_settings(db, course)


@router.patch("/courses/{course_id}/enrolment", response_model=EnrolmentSettingsSchema)
def update_enrolment(
    body: UpdateAccessBody,
    course: Course = Depends(managed_course),
    db: Session = Depends(get_db),
):
    """Choose who can enrol. Enrolled students stay. Owner, instructor or admin."""
    enrolment_service.set_access(db, course, body.access)
    return enrolment_service.get_settings(db, course)


@router.post("/courses/{course_id}/enrolment/link", response_model=EnrolmentSettingsSchema)
def replace_link(course: Course = Depends(managed_course), db: Session = Depends(get_db)):
    """Replace the link: the old one stops working. Owner, instructor or admin."""
    enrolment_service.replace_link(db, course)
    return enrolment_service.get_settings(db, course)


@router.delete(
    "/courses/{course_id}/enrolment/students/{user_id}", response_model=EnrolmentSettingsSchema
)
def remove_student(
    user_id: str = Path(min_length=1, max_length=36, description="Student UUID"),
    course: Course = Depends(managed_course),
    db: Session = Depends(get_db),
):
    """Remove a student from the course. Owner, instructor or admin."""
    if not enrolment_service.remove_student(db, course.id, user_id):
        raise NotFoundError("Student", user_id)
    return enrolment_service.get_settings(db, course)


@router.post("/courses/{course_id}/enrol", response_model=CourseSchema)
@limiter.limit("20/minute")
def enrol_in_open_course(
    request: Request,
    course_id: str = _COURSE_ID,
    db: Session = Depends(get_db),
    current_user: TokenPayload = Depends(get_current_user),
):
    """Enrol in an open course. Who can read the course already gets the same answer."""
    course = course_service.get_course(db, course_id)
    if course is not None and course.access == "open":
        enrolment_service.enrol(db, course, current_user.sub)
    elif course is None or not can_read_course(db, current_user, course_id=course_id):
        raise NotFoundError("Course", course_id)
    return course


@router.get("/join/{code}", response_model=CourseInvitationSchema)
@_limit_guesses
def get_invitation(
    request: Request,
    code: str = _CODE,
    db: Session = Depends(get_db),
    current_user: TokenPayload = Depends(get_current_user),
):
    """The course a link leads to, to confirm before enrolling."""
    course = _linked_course(db, code)
    return CourseInvitationSchema(
        course_id=course.id,
        title=course.title,
        description=course.description,
        can_read=can_read_course(db, current_user, course_id=course.id),
    )


@router.post("/join/{code}", response_model=CourseSchema)
@_limit_guesses
def join_with_link(
    request: Request,
    code: str = _CODE,
    db: Session = Depends(get_db),
    current_user: TokenPayload = Depends(get_current_user),
):
    """Enrol in the course of a link."""
    course = _linked_course(db, code)
    enrolment_service.enrol(db, course, current_user.sub)
    return course
