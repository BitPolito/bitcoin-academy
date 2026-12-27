"""Course service - business logic for course and lesson retrieval."""
from typing import Dict, List, Optional

from sqlalchemy.orm import Session

from app.db.models import Course, Lesson
from app.repositories import course_repo
from app.schemas.course_schemas import CourseSchema
from app.schemas.pagination import encode_cursor


def list_courses_page(
    db: Session, *, after_id: str | None, limit: int, reader_id: str | None = None
) -> tuple[List[CourseSchema], str | None]:
    """Of an open course that the user has not joined, show only what is needed to choose it."""
    rows, has_more = course_repo.get_courses_page(
        db, after_id=after_id, limit=limit, reader_id=reader_id
    )
    courses = [
        CourseSchema(
            id=course.id,
            title=course.title,
            description=course.description,
            owner_id=course.owner_id if can_read else None,
            can_read=can_read,
        )
        for course, can_read in rows
    ]
    next_cursor = encode_cursor(courses[-1].id) if has_more and courses else None
    return courses, next_cursor


def get_course(db: Session, course_id: str) -> Optional[Course]:
    return course_repo.get_course_by_id(db, course_id)


def get_course_lessons(db: Session, course_id: str, published_only: bool = False) -> List[Lesson]:
    return course_repo.get_lessons_by_course_id(db, course_id, published_only=published_only)


def get_lesson(db: Session, lesson_id: str) -> Optional[Lesson]:
    return course_repo.get_lesson_by_id(db, lesson_id)


def create_course(
    db: Session, title: str, description: Optional[str] = None, owner_id: Optional[str] = None
) -> Course:
    return course_repo.create_course(db, title=title, description=description, owner_id=owner_id)


def update_course(db: Session, course_id: str, **fields: object) -> Optional[Course]:
    """Forward only the fields the caller actually provided (partial update)."""
    return course_repo.update_course(db, course_id=course_id, **fields)


def delete_course(db: Session, course_id: str) -> Optional[Dict[str, int]]:
    """Delete a course and every entity it owns.

    Order: document rows first, then the DB-level cascade (quizzes, lessons,
    chapters, generation runs, progress — course_repo) and certificate
    revocation, then, after the commit, each document's files and index
    entries and the semantic cache.

    Everything DB-side is committed exactly once, at the end. Document
    deletions and the cascade no longer commit individually — a mid-delete
    exception (e.g. deleting document 3 of 5) now rolls back everything
    instead of leaving some documents permanently gone while the course
    stays is_active=True with its chapters/lessons/quizzes still intact.
    Files and index entries are removed only after that commit, so a
    rolled-back deletion loses nothing.

    Returns None if the course doesn't exist, otherwise a counts dict
    (document_count, plus every key from course_repo.delete_course_cascade,
    plus certificates_revoked and cache_keys_invalidated).
    """
    from app.db.models import Certificate
    from app.repositories import document_repo
    from app.services import cache_service, document_service

    course = course_repo.get_course_by_id(db, course_id)
    if course is None:
        return None

    document_ids = [doc.id for doc in document_repo.list_by_course(db, course_id)]
    for document_id in sorted(document_ids):  # two deletions lock the documents in the same order
        document_service.delete_document(db, document_id, commit=False)
    # Deleting a document marks its lessons as stale: write that before they are deleted too.
    db.flush()

    counts = course_repo.delete_course_cascade(db, course_id)
    if counts is None:
        return None
    counts["documents"] = len(document_ids)

    certs = db.query(Certificate).filter(
        Certificate.course_id == course_id, Certificate.revoked == False  # noqa: E712
    ).all()
    for cert in certs:
        cert.revoked = True
    counts["certificates_revoked"] = len(certs)

    db.commit()

    for document_id in document_ids:
        document_service.remove_document_artifacts(course_id, document_id)
    counts["cache_keys_invalidated"] = cache_service.invalidate_course(course_id)

    return counts
