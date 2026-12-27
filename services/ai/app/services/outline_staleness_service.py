"""Precise outline invalidation driven by persisted source snapshots."""
import hashlib
import json
import re
from bisect import bisect_left, bisect_right
from datetime import datetime, timezone
from itertools import accumulate

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.db.models import (
    Chapter,
    ChunkParent,
    Course,
    CourseDocument,
    DocumentStatus,
    GenerationRun,
    GenerationRunStatus,
    Lesson,
)

# How far a passage is looked for, in characters without white space. More than a new run
# can add between two passages, and a limit on the time spent on passages that are gone.
_SEARCH_WINDOW = 200_000


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def source_snapshot(db: Session, chunk_ids: list[str]) -> list[dict[str, str]]:
    rows = {row.id: row for row in db.query(ChunkParent).filter(ChunkParent.id.in_(chunk_ids)).all()}
    return [
        {"chunk_id": chunk_id, "document_id": rows[chunk_id].doc_id,
         "content_hash": hashlib.sha256(rows[chunk_id].text.encode()).hexdigest()}
        for chunk_id in chunk_ids if chunk_id in rows
    ]


def _mark_outline(db: Session, course_id: str, reason: str) -> None:
    """Flag the outline of the course, if the course has one or is getting its first."""
    course = db.query(Course).filter(Course.id == course_id).first()
    has_outline = db.query(Chapter).filter(Chapter.course_id == course_id).first() or (
        db.query(GenerationRun).filter(
            GenerationRun.course_id == course_id,
            GenerationRun.status.in_((GenerationRunStatus.QUEUED, GenerationRunStatus.RUNNING)),
        ).first()
    )
    if course is None or not has_outline:
        return
    course.outline_stale = True
    course.outline_stale_reason = reason
    course.outline_stale_at = _now()


def mark_new_document(db: Session, course_id: str, filename: str) -> None:
    _mark_outline(db, course_id, f'New source "{filename}" is ready for outline review.')


def mark_document_changed(db: Session, document_id: str, reason: str) -> int:
    document = db.query(CourseDocument).filter(CourseDocument.id == document_id).first()
    if document is not None:
        _mark_outline(db, document.course_id, reason)
    direct_ids = {row.id for row in db.query(ChunkParent.id).filter(ChunkParent.doc_id == document_id).all()}
    lessons = db.query(Lesson).join(Chapter).all()
    affected: list[Lesson] = []
    for lesson in lessons:
        snapshot = json.loads(lesson.source_snapshot_json or "[]")
        refs = set(json.loads(lesson.source_refs_json or "[]"))
        if any(item.get("document_id") == document_id for item in snapshot) or refs.intersection(direct_ids):
            affected.append(lesson)
    stamp = _now()
    chapter_ids = set()
    for lesson in affected:
        lesson.is_stale = True
        lesson.stale_reason = reason
        lesson.stale_at = stamp
        chapter_ids.add(lesson.chapter_id)
    for chapter in db.query(Chapter).filter(Chapter.id.in_(chapter_ids)).all():
        chapter.is_stale = True
        chapter.stale_reason = reason
        chapter.stale_at = stamp
        chapter.course.outline_stale = True
        chapter.course.outline_stale_reason = reason
        chapter.course.outline_stale_at = stamp
    return len(affected)


def documents_in_progress(db: Session, course_id: str) -> set[str]:
    """The documents whose text is about to change."""
    return {row.id for row in db.query(CourseDocument.id).filter(
        CourseDocument.course_id == course_id,
        CourseDocument.status.in_((DocumentStatus.UPLOADING, DocumentStatus.PROCESSING)),
    )}


def clear_after_run(db: Session, course_id: str, read_ids: set[str], since: str) -> None:
    """End a run that read the documents *read_ids* and started at *since* (ISO time).

    The mark stays when the material changed during the run, and is set when the run did not
    read a document.
    """
    course = db.query(Course).filter(Course.id == course_id).first()
    if course is None or (course.outline_stale and (course.outline_stale_at or "") >= since):
        return
    missing = db.query(CourseDocument.filename).filter(
        CourseDocument.course_id == course_id,
        CourseDocument.status != DocumentStatus.ERROR,
        CourseDocument.id.notin_(read_ids),
    ).first()
    course.outline_stale = missing is not None
    course.outline_stale_reason = f'Source "{missing.filename}" is not in this outline.' if missing else None
    course.outline_stale_at = _now() if missing else None


def _new_places(
    old: list[tuple[str, str]], new: list[tuple[str, str]], cited: set[str]
) -> dict[str, list[str]]:
    """For each old (id, text), the ids of the new ones that hold its text.

    Both are in document order, so a text is looked for after the one before it. When it is
    not there, the *cited* ones are looked for in the whole document. White space is ignored.
    """
    texts = ["".join(text.split()) for _, text in new]
    starts = [0, *accumulate(map(len, texts))]
    document = "".join(texts)
    # The same text with a line break before each passage, to find a passage by its start.
    lines = "".join(f"\n{text}" for text in texts)
    line_starts = [start + i for i, start in enumerate(starts)]

    def find(text: str, position: int, window: int) -> int:
        line_start = line_starts[bisect_left(starts, position)]
        found = lines.find("\n" + text, line_start, line_start + 1 + len(text) + window)
        if found >= 0:
            return starts[bisect_left(line_starts, found)]
        return document.find(text, position, position + len(text) + window)

    places: dict[str, list[str]] = {}
    position = 0
    for old_id, old_text in old:
        places[old_id] = []
        text = "".join(old_text.split())
        # An empty table row is not stored any more: a later table would match it.
        if not any(map(str.isalnum, text)):
            continue
        start = find(text, position, _SEARCH_WINDOW)
        if start >= 0:
            position = start + len(text)
        elif old_id in cited:
            start = find(text, 0, len(document))
        if start >= 0:
            first, end = bisect_right(starts, start) - 1, bisect_left(starts, start + len(text))
            places[old_id] = [new_id for new_id, _ in new[first:end]]
    return places


def move_sources(
    db: Session, course_id: str, document_id: str, new_parents: list[tuple[str, str]]
) -> None:
    """Make lessons name the passages that hold their sources after a new run of a document.

    Call it before the (id, text) of *new_parents* replace the stored rows, and commit both
    together: the ids are positions, so the same id can name another text afterwards.
    """
    lessons = db.query(Lesson).join(Chapter).filter(
        Chapter.course_id == course_id, Lesson.source_refs_json.isnot(None)
    ).all()
    cited = {ref for lesson in lessons for ref in json.loads(lesson.source_refs_json or "[]")}
    old_parents = (
        db.query(ChunkParent.id, ChunkParent.text)
        .filter(ChunkParent.doc_id == document_id)
        .order_by(func.length(ChunkParent.id), ChunkParent.id)
        .all()
    ) if cited else []
    if cited.isdisjoint(row.id for row in old_parents):
        return
    places = _new_places([(row.id, row.text) for row in old_parents], new_parents, cited)
    from app.services.lesson_service import compute_content_hash  # noqa: PLC0415 - circular

    for lesson in lessons:
        refs = json.loads(lesson.source_refs_json or "[]")
        moved = list(dict.fromkeys(new_id for ref in refs for new_id in places.get(ref, [ref])))
        if moved == refs:
            continue
        is_generated = lesson.content_hash == compute_content_hash(lesson)
        lesson.source_refs_json = json.dumps(moved)
        if is_generated:  # new names for its sources are no reason to generate it again
            lesson.content_hash = compute_content_hash(lesson)
        if lesson.source_snapshot_json:
            snapshot: dict[str, dict] = {}
            for source in json.loads(lesson.source_snapshot_json):
                for new_id in places.get(source["chunk_id"], [source["chunk_id"]]):
                    snapshot.setdefault(new_id, {**source, "chunk_id": new_id})
            lesson.source_snapshot_json = json.dumps(list(snapshot.values()))


def mark_overlapping_new_source(db: Session, document_id: str) -> int:
    """Flag existing lessons whose titles substantially overlap a newly ingested source."""
    document = db.query(CourseDocument).filter(CourseDocument.id == document_id).first()
    if document is None:
        return 0
    text = " ".join(
        row.text for row in db.query(ChunkParent).filter(ChunkParent.doc_id == document_id).all()
    ).lower()
    source_terms = set(re.findall(r"[a-z0-9]{4,}", text))
    affected = 0
    stamp = _now()
    lessons = db.query(Lesson).join(Chapter).filter(Chapter.course_id == document.course_id).all()
    for lesson in lessons:
        title_terms = set(re.findall(r"[a-z0-9]{4,}", f"{lesson.title} {lesson.description or ''}".lower()))
        if title_terms and len(title_terms.intersection(source_terms)) / len(title_terms) >= 0.5:
            lesson.is_stale = True
            lesson.stale_reason = f'New source "{document.filename}" overlaps this lesson.'
            lesson.stale_at = stamp
            lesson.chapter.is_stale = True
            lesson.chapter.stale_reason = lesson.stale_reason
            lesson.chapter.stale_at = stamp
            affected += 1
    return affected


def accept_item(item: Chapter | Lesson) -> None:
    item.is_stale = False
    item.stale_reason = None
    item.stale_at = None


def clear_resolved(db: Session, course_id: str) -> None:
    """Drop chapter and course flags that no longer have a stale lesson behind them.

    Call it after a stale lesson is accepted, regenerated or deleted: the review
    page has no other way to dismiss the course banner.
    """
    db.flush()  # the session does not autoflush
    stale_chapter_ids = {
        row.chapter_id
        for row in db.query(Lesson.chapter_id).join(Chapter).filter(
            Chapter.course_id == course_id, Lesson.is_stale == True
        )
    }
    for chapter in db.query(Chapter).filter(Chapter.course_id == course_id, Chapter.is_stale == True):
        if chapter.id not in stale_chapter_ids:
            accept_item(chapter)
    if not stale_chapter_ids:
        course = db.query(Course).filter(Course.id == course_id).one()
        course.outline_stale = False
        course.outline_stale_reason = None
        course.outline_stale_at = None
