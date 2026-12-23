"""Enrolment repository - data access for the students of a course."""
from typing import Any, Optional, Sequence

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import Course, Enrolment, User


def list_students(db: Session, course_id: str) -> Sequence[Any]:
    return (
        db.query(Enrolment.user_id, User.email, User.display_name, Enrolment.enrolled_at)
        .join(User, User.id == Enrolment.user_id)
        .filter(Enrolment.course_id == course_id)
        .order_by(Enrolment.enrolled_at, Enrolment.user_id)
        .all()
    )


def add_student(db: Session, course_id: str, user_id: str) -> None:
    """Enrol a student. Nothing changes for one who is enrolled already."""
    if db.get(Enrolment, (user_id, course_id)) is not None:
        return
    db.add(Enrolment(user_id=user_id, course_id=course_id))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        # Two requests at once: the other one has enrolled the student.
        if db.get(Enrolment, (user_id, course_id)) is None:
            raise


def remove_student(db: Session, course_id: str, user_id: str) -> bool:
    removed = (
        db.query(Enrolment)
        .filter(Enrolment.course_id == course_id, Enrolment.user_id == user_id)
        .delete(synchronize_session=False)
    )
    db.commit()
    return removed > 0


def get_course_by_join_code(db: Session, code: str) -> Optional[Course]:
    """The course of a link that works. The link of a private course does not."""
    return (
        db.query(Course)
        .filter(Course.join_code == code, Course.access != "private", Course.is_active == True)
        .first()
    )
