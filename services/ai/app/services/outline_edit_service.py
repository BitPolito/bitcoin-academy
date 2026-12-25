"""Transactional manual editing operations for generated course outlines."""
import uuid
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.core.errors import NotFoundError, ValidationError_
from app.db.models import Chapter, Lesson
from app.repositories import course_repo
from app.schemas.outline_schemas import OutlineActionBody
from app.services.outline_staleness_service import accept_item, clear_resolved


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def mark_edited(item: Chapter | Lesson) -> None:
    item.is_human_modified = True
    item.human_modified_at = _now()


def _chapters(db: Session, course_id: str) -> list[Chapter]:
    return db.query(Chapter).filter(Chapter.course_id == course_id).order_by(Chapter.order_index).all()


def _chapter(db: Session, course_id: str, chapter_id: str | None) -> Chapter:
    row = db.query(Chapter).filter(Chapter.id == chapter_id, Chapter.course_id == course_id).first()
    if row is None:
        raise NotFoundError("Chapter", chapter_id)
    return row


def _lesson(db: Session, course_id: str, lesson_id: str | None) -> Lesson:
    row = (db.query(Lesson).join(Chapter).filter(
        Lesson.id == lesson_id, Chapter.course_id == course_id
    ).first())
    if row is None:
        raise NotFoundError("Lesson", lesson_id)
    return row


def _require_same_status(source: Chapter, target: Chapter) -> None:
    """Moving lessons between a published and a draft chapter would hide or publish them unnoticed."""
    if source.status != target.status:
        raise ValidationError_(
            "One chapter is published and the other is a draft. Publish the draft one first."
        )


def normalize_chapters(db: Session, course_id: str) -> None:
    for index, chapter in enumerate(_chapters(db, course_id)):
        chapter.order_index = index


def normalize_lessons(db: Session, chapter_id: str) -> None:
    rows = db.query(Lesson).filter(Lesson.chapter_id == chapter_id).order_by(Lesson.order_index).all()
    for index, lesson in enumerate(rows):
        lesson.order_index = index


def apply_action(db: Session, course_id: str, body: OutlineActionBody) -> None:
    """Apply one edit atomically. Moving rows preserves their content, quizzes and provenance."""
    action = body.action
    if action == "create_chapter":
        chapter = Chapter(id=str(uuid.uuid4()), course_id=course_id, title=body.title or "New chapter",
                          description=body.description, status="draft", order_index=len(_chapters(db, course_id)))
        mark_edited(chapter)
        db.add(chapter)
    elif action == "create_lesson":
        chapter = _chapter(db, course_id, body.chapter_id)
        count = db.query(Lesson).filter(Lesson.chapter_id == chapter.id).count()
        lesson = Lesson(id=str(uuid.uuid4()), chapter_id=chapter.id, title=body.title or "New lesson",
                        description=body.description, content="", status="draft", order_index=count)
        mark_edited(lesson)
        mark_edited(chapter)
        db.add(lesson)
    elif action == "rename_chapter":
        chapter = _chapter(db, course_id, body.chapter_id)
        chapter.title = body.title or chapter.title
        if body.description is not None:
            chapter.description = body.description
        mark_edited(chapter)
    elif action == "rename_lesson":
        lesson = _lesson(db, course_id, body.lesson_id)
        lesson.title = body.title or lesson.title
        if body.description is not None:
            lesson.description = body.description
        mark_edited(lesson)
    elif action == "reorder_chapters":
        chapter_rows = _chapters(db, course_id)
        if (
            len(body.ordered_ids) != len(chapter_rows)
            or set(body.ordered_ids) != {row.id for row in chapter_rows}
        ):
            raise ValidationError_("ordered_ids must contain every chapter exactly once.")
        chapters_by_id = {row.id: row for row in chapter_rows}
        for index, row_id in enumerate(body.ordered_ids):
            chapters_by_id[row_id].order_index = index
            mark_edited(chapters_by_id[row_id])
    elif action == "reorder_lessons":
        chapter = _chapter(db, course_id, body.chapter_id)
        lesson_rows = db.query(Lesson).filter(Lesson.chapter_id == chapter.id).all()
        if (
            len(body.ordered_ids) != len(lesson_rows)
            or set(body.ordered_ids) != {row.id for row in lesson_rows}
        ):
            raise ValidationError_("ordered_ids must contain every lesson in the chapter exactly once.")
        lessons_by_id = {row.id: row for row in lesson_rows}
        for index, row_id in enumerate(body.ordered_ids):
            lessons_by_id[row_id].order_index = index
            mark_edited(lessons_by_id[row_id])
        mark_edited(chapter)
    elif action == "move_lesson":
        lesson = _lesson(db, course_id, body.lesson_id)
        source = _chapter(db, course_id, lesson.chapter_id)
        target = _chapter(db, course_id, body.target_chapter_id)
        if source.id == target.id:
            raise ValidationError_("Target chapter must be different.")
        _require_same_status(source, target)
        # Count before changing the relationship: a query after assignment can
        # autoflush and include the moved lesson, leaving a gap in order_index.
        target_index = db.query(Lesson).filter(Lesson.chapter_id == target.id).count()
        lesson.chapter = target
        lesson.order_index = target_index
        mark_edited(lesson)
        mark_edited(source)
        mark_edited(target)
        db.flush()
        normalize_lessons(db, source.id)
        normalize_lessons(db, target.id)
    elif action == "merge_chapters":
        source = _chapter(db, course_id, body.chapter_id)
        target = _chapter(db, course_id, body.target_chapter_id)
        if source.id == target.id:
            raise ValidationError_("A chapter cannot be merged into itself.")
        _require_same_status(source, target)
        next_index = db.query(Lesson).filter(Lesson.chapter_id == target.id).count()
        for lesson in sorted(source.lessons, key=lambda item: item.order_index):
            lesson.chapter = target
            lesson.order_index = next_index
            next_index += 1
            mark_edited(lesson)
        mark_edited(target)
        course_repo.delete_chapters_cascade(db, [source.id])
        normalize_chapters(db, course_id)
    elif action == "split_chapter":
        source = _chapter(db, course_id, body.chapter_id)
        selected = [row for row in source.lessons if row.id in set(body.lesson_ids)]
        if not selected or len(selected) == len(source.lessons):
            raise ValidationError_("Select some, but not all, lessons to split into a new chapter.")
        for chapter in _chapters(db, course_id):
            if chapter.order_index > source.order_index:
                chapter.order_index += 1
        new = Chapter(id=str(uuid.uuid4()), course_id=course_id, title=body.title or f"{source.title} (split)",
                      description=body.description, status=source.status, order_index=source.order_index + 1)
        mark_edited(source)
        mark_edited(new)
        db.add(new)
        db.flush()
        for index, lesson in enumerate(sorted(selected, key=lambda item: item.order_index)):
            lesson.chapter = new
            lesson.order_index = index
            mark_edited(lesson)
        db.flush()  # the session does not autoflush: the query below must not see the moved lessons
        normalize_lessons(db, source.id)
        normalize_chapters(db, course_id)
    elif action == "delete_lesson":
        lesson = _lesson(db, course_id, body.lesson_id)
        chapter = _chapter(db, course_id, lesson.chapter_id)
        was_stale = lesson.is_stale
        course_repo.delete_lessons_cascade(db, [lesson.id])
        normalize_lessons(db, chapter.id)
        if was_stale:
            clear_resolved(db, course_id)
        mark_edited(chapter)
    elif action == "delete_chapter":
        chapter = _chapter(db, course_id, body.chapter_id)
        if chapter.lessons and not body.delete_lessons and not body.target_chapter_id:
            raise ValidationError_("Chapter has lessons; confirm deletion or provide target_chapter_id.")
        if body.target_chapter_id:
            target = _chapter(db, course_id, body.target_chapter_id)
            if target.id == chapter.id:
                raise ValidationError_("Target chapter must be different.")
            _require_same_status(chapter, target)
            next_index = len(target.lessons)
            for lesson in sorted(chapter.lessons, key=lambda item: item.order_index):
                lesson.chapter = target
                lesson.order_index = next_index
                next_index += 1
                mark_edited(lesson)
            mark_edited(target)
        was_stale = chapter.is_stale
        course_repo.delete_chapters_cascade(db, [chapter.id])
        normalize_chapters(db, course_id)
        if was_stale:
            clear_resolved(db, course_id)
    elif action == "accept_stale":
        if body.lesson_id:
            accept_item(_lesson(db, course_id, body.lesson_id))
        elif body.chapter_id:
            chapter = _chapter(db, course_id, body.chapter_id)
            accept_item(chapter)
            for lesson in chapter.lessons:
                accept_item(lesson)
        else:
            raise ValidationError_("chapter_id or lesson_id is required.")
        clear_resolved(db, course_id)
    db.commit()
