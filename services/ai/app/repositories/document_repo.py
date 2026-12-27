"""Document repository - data access for course documents."""
import json
from typing import List, Optional

from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session

from app.db.models import ChunkParent, CourseDocument


# The number in an id has at least four digits: p10000 comes after p9999.
_DOCUMENT_ORDER = (func.length(ChunkParent.id), ChunkParent.id)


def list_parent_sections(db: Session, document_id: str) -> List[tuple[str, str, int]]:
    """The id, section and text length of every passage, in document order."""
    rows = (
        db.query(ChunkParent.id, ChunkParent.citation_section, func.length(ChunkParent.text))
        .filter(ChunkParent.doc_id == document_id)
        .order_by(*_DOCUMENT_ORDER)
        .all()
    )
    return [(row[0], row[1], row[2]) for row in rows]


def list_parents(db: Session, document_id: str, *, offset: int, limit: int) -> List[ChunkParent]:
    return (
        db.query(ChunkParent)
        .filter(ChunkParent.doc_id == document_id)
        .order_by(*_DOCUMENT_ORDER)
        .offset(offset)
        .limit(limit)
        .all()
    )


def list_parents_on_page(db: Session, document_id: str, page: int) -> List[ChunkParent]:
    return (
        db.query(ChunkParent)
        .filter(ChunkParent.doc_id == document_id, ChunkParent.citation_page == page)
        .order_by(*_DOCUMENT_ORDER)
        .all()
    )


def list_by_course(db: Session, course_id: str) -> List[CourseDocument]:
    return (
        db.query(CourseDocument)
        .filter(CourseDocument.course_id == course_id)
        .order_by(CourseDocument.created_at.desc())
        .all()
    )


def list_page_by_course(
    db: Session,
    course_id: str,
    *,
    after: tuple[str, str] | None,
    limit: int,
) -> tuple[List[CourseDocument], bool]:
    query = db.query(CourseDocument).filter(CourseDocument.course_id == course_id)
    if after is not None:
        created_at, document_id = after
        query = query.filter(
            or_(
                CourseDocument.created_at < created_at,
                and_(CourseDocument.created_at == created_at, CourseDocument.id < document_id),
            )
        )
    rows = (
        query.order_by(CourseDocument.created_at.desc(), CourseDocument.id.desc())
        .limit(limit + 1)
        .all()
    )
    return rows[:limit], len(rows) > limit


def get_by_id(db: Session, document_id: str) -> Optional[CourseDocument]:
    return db.query(CourseDocument).filter(CourseDocument.id == document_id).first()


def get_locked(db: Session, document_id: str) -> Optional[CourseDocument]:
    """The document, locked until the transaction ends.

    Before any other write for it, as in the pipeline, so that the two cannot deadlock.
    """
    return db.query(CourseDocument).filter(CourseDocument.id == document_id).with_for_update().first()


def existing_ids(db: Session, document_ids: set[str]) -> set[str]:
    rows = db.query(CourseDocument.id).filter(CourseDocument.id.in_(document_ids)).all()
    return {row.id for row in rows}


def create(db: Session, doc: CourseDocument) -> CourseDocument:
    db.add(doc)
    db.commit()
    db.refresh(doc)
    return doc


def delete(db: Session, doc: CourseDocument, commit: bool = True) -> None:
    db.delete(doc)
    if commit:
        db.commit()
