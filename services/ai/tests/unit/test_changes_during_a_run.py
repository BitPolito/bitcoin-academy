"""A change of the material during a generation still asks for a review (#509)."""
from unittest.mock import AsyncMock, patch

import pytest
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
    Section,
)
from app.services.lesson_service import process_lesson
from app.services.outline_service import generate_outline
from app.services.outline_staleness_service import mark_document_changed, mark_new_document

_TOPIC = {"title": "Blocks", "key_concepts": [], "difficulty": "beginner",
          "source_chunk_ids": ["p1"], "source_doc_id": "doc"}
_OUTLINE = {"chapters": [{"title": "New", "lessons": [{"title": "Blocks", "candidate_indices": [0]}]}]}


@pytest.fixture
def course(db):
    course = Course(id="c", title="Course", section=Section(title="S"))
    db.add(course)
    db.flush()
    db.add(CourseDocument(id="doc", course_id="c", filename="blocks.pdf", size=1, status=DocumentStatus.READY))
    db.add(ChunkParent(id="p1", doc_id="doc", course_id="c", text="A block.", citation_section="", citation_page=1))
    db.add(GenerationRun(id="run", course_id="c", doc_ids_json="[]", prompt_version="v1",
                         status=GenerationRunStatus.QUEUED))
    db.commit()
    return course


def _document(db, name, status):
    db.add(CourseDocument(id=name, course_id="c", filename=f"{name}.pdf", size=1, status=status))
    db.commit()


async def _generate(db, during=lambda: None):
    async def reduce(_candidates):
        during()
        db.commit()
        return _OUTLINE

    with patch("app.services.outline_service._map_document", new_callable=AsyncMock, return_value=[_TOPIC]), \
         patch("app.services.outline_service._reduce", side_effect=reduce):
        await generate_outline(course_id="c", doc_ids=["doc"], db=db, run_id="run")
    assert db.get(GenerationRun, "run").status == GenerationRunStatus.DONE
    db.expire_all()


@pytest.mark.asyncio
async def test_an_old_mark_is_cleared_when_nothing_changes(db, course):
    course.outline_stale, course.outline_stale_at = True, "2026-01-01T00:00:00+00:00"
    db.commit()
    await _generate(db)
    assert course.outline_stale is False


@pytest.mark.asyncio
async def test_a_failed_document_does_not_ask_for_a_review(db, course):
    _document(db, "broken", DocumentStatus.ERROR)
    await _generate(db)
    assert course.outline_stale is False


@pytest.mark.asyncio
@pytest.mark.parametrize("has_outline", [True, False])
async def test_a_document_changed_during_the_run_keeps_the_mark(db, course, has_outline):
    if has_outline:
        db.add(Chapter(id="old", course_id="c", title="Old", order_index=0, status="draft"))
        db.commit()
    await _generate(db, during=lambda: mark_document_changed(db, "doc", "blocks.pdf is being reprocessed."))
    assert (course.outline_stale, course.outline_stale_reason) == (True, "blocks.pdf is being reprocessed.")


@pytest.mark.asyncio
async def test_a_document_uploaded_during_the_run_keeps_the_mark(db, course):
    def upload():
        mark_new_document(db, "c", "new.pdf")
        _document(db, "new", DocumentStatus.PROCESSING)

    await _generate(db, during=upload)
    assert "new.pdf" in course.outline_stale_reason


@pytest.mark.asyncio
async def test_a_document_still_in_processing_at_the_start_sets_the_mark(db, course):
    _document(db, "slow", DocumentStatus.PROCESSING)
    await _generate(db, during=lambda: db.query(CourseDocument).update({"status": DocumentStatus.READY}))
    assert course.outline_stale_reason == 'Source "slow.pdf" is not in this outline.'


@pytest.mark.asyncio
async def test_a_source_in_processing_at_the_start_sets_the_mark(db, course):
    db.get(CourseDocument, "doc").status = DocumentStatus.PROCESSING
    db.commit()
    await _generate(db)
    assert course.outline_stale_reason == 'Source "blocks.pdf" is not in this outline.'


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [None, "during", "in processing"])
async def test_a_lesson_keeps_the_mark_only_when_its_source_changes(db, engine, course, change):
    chapter = Chapter(id="ch", course_id="c", title="Ch", order_index=0, status="draft", is_stale=True)
    lesson = Lesson(id="ls", chapter=chapter, title="Blocks", content="", order_index=0, status="draft",
                    source_refs_json='["p1"]', is_stale=True, stale_at="2026-01-01T00:00:00+00:00")
    db.add_all([chapter, lesson])
    if change == "in processing":
        db.get(CourseDocument, "doc").status = DocumentStatus.PROCESSING
    db.commit()

    async def write(*_args):
        if change == "during":
            with Session(engine) as other:  # an upload uses its own session
                mark_document_changed(other, "doc", "Changed.")
                other.commit()
        return {"content": "A block."}

    with patch("app.services.lesson_service._generate_content", side_effect=write), \
         patch("app.services.lesson_service._judge_groundedness", new_callable=AsyncMock,
               return_value={"faithful": True}), \
         patch("app.services.lesson_service._generate_quiz_data", new_callable=AsyncMock, return_value=None):
        await process_lesson("ls", db)

    db.expire_all()
    assert lesson.content == "A block."
    assert lesson.is_stale is (change is not None)
