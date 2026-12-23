"""Enrolment service - who can enrol in a course, its link and its students."""
import secrets
from typing import Optional

from sqlalchemy.orm import Session

from app.db.models import Course
from app.repositories import enrolment_repo
from app.schemas.enrolment_schemas import CourseAccess, EnrolmentSettingsSchema


def get_settings(db: Session, course: Course) -> EnrolmentSettingsSchema:
    students = enrolment_repo.list_students(db, course.id)
    return EnrolmentSettingsSchema.model_validate(
        {"access": course.access, "join_code": course.join_code, "students": students}
    )


def set_access(db: Session, course: Course, access: CourseAccess) -> None:
    course.access = access
    if access == "private":
        course.join_code = None  # a shared link must not work again when the course reopens
    if access == "link" and course.join_code is None:
        course.join_code = _new_code()
    db.commit()


def replace_link(db: Session, course: Course) -> None:
    course.join_code = _new_code()
    db.commit()


def _new_code() -> str:
    return secrets.token_urlsafe(16)


def enrol(db: Session, course: Course, user_id: str) -> None:
    """Owners read their course without an enrolment."""
    if course.owner_id != user_id:
        enrolment_repo.add_student(db, course.id, user_id)


def remove_student(db: Session, course_id: str, user_id: str) -> bool:
    return enrolment_repo.remove_student(db, course_id, user_id)


def get_course_by_link(db: Session, code: str) -> Optional[Course]:
    return enrolment_repo.get_course_by_join_code(db, code)
