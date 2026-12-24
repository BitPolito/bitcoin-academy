import json
import uuid

import pytest

from app.db.models import Chapter, ChunkParent, Course, CourseDocument, Lesson, Section
from app.services.outline_staleness_service import (
    mark_document_changed,
    mark_new_document,
    mark_overlapping_new_source,
    move_sources,
    source_snapshot,
)
from app.services.lesson_service import compute_content_hash
from tests.conftest import make_course_with_lessons


def test_document_change_marks_only_sourced_lessons_and_preserves_human_edits(db):
    course, lessons = make_course_with_lessons(db)
    document = CourseDocument(id=str(uuid.uuid4()), course_id=course.id, filename="source.pdf", size=10)
    parent = ChunkParent(
        id="source-chunk", doc_id=document.id, course_id=course.id, text="Stable source text",
        citation_label="p1", citation_page=1, citation_section="Intro",
    )
    db.add_all([document, parent])
    db.flush()
    lessons[0].source_refs_json = json.dumps([parent.id])
    lessons[0].source_snapshot_json = json.dumps(source_snapshot(db, [parent.id]))
    lessons[0].is_human_modified = True
    db.commit()

    assert mark_document_changed(db, document.id, "Source was deleted") == 1
    db.commit()

    assert lessons[0].is_stale is True
    assert lessons[0].stale_reason == "Source was deleted"
    assert lessons[0].is_human_modified is True
    assert lessons[0].content == "Content."
    assert lessons[1].is_stale is False
    assert lessons[0].chapter.is_stale is True
    assert course.outline_stale is True


def test_source_snapshot_detects_parser_content_changes(db):
    course, _ = make_course_with_lessons(db)
    parent = ChunkParent(
        id="same-id", doc_id="doc-1", course_id=course.id, text="Version one",
        citation_label="p1", citation_page=1, citation_section="Intro",
    )
    db.add(parent)
    db.commit()
    first = source_snapshot(db, [parent.id])
    parent.text = "Version two"
    db.commit()
    second = source_snapshot(db, [parent.id])
    assert first[0]["chunk_id"] == second[0]["chunk_id"]
    assert first[0]["content_hash"] != second[0]["content_hash"]


def test_new_document_marks_course_and_only_overlapping_lessons(db):
    course, lessons = make_course_with_lessons(db)
    lessons[0].title = "Bitcoin mining difficulty"
    lessons[1].title = "Wallet privacy"
    document = CourseDocument(id=str(uuid.uuid4()), course_id=course.id, filename="mining.pdf", size=10)
    parent = ChunkParent(
        id="mining-chunk", doc_id=document.id, course_id=course.id,
        text="Bitcoin mining difficulty adjusts over time.", citation_label="p1",
        citation_page=1, citation_section="Mining",
    )
    db.add_all([document, parent])
    db.commit()

    mark_new_document(db, course.id, document.filename)
    assert course.outline_stale is True
    assert mark_overlapping_new_source(db, document.id) == 1
    assert lessons[0].is_stale is True
    assert lessons[1].is_stale is False


def _lesson_with_sources(db, texts: list[str], refs: list[str]):
    """A generated lesson that cites *refs*, in a course with document "doc" and another one."""
    course, lessons = make_course_with_lessons(db)
    rows = {f"doc_p{i:04d}": text for i, text in enumerate(texts)} | {"other_p0001": "Another file."}
    db.add_all(
        ChunkParent(id=id_, doc_id=id_.split("_")[0], course_id=course.id, text=text)
        for id_, text in rows.items()
    )
    db.flush()
    for lesson in lessons:
        lesson.source_refs_json = json.dumps(["other_p0001"])
    lesson = lessons[0]
    lesson.source_refs_json = json.dumps(refs)
    lesson.source_snapshot_json = json.dumps(source_snapshot(db, refs))
    lesson.content_hash = compute_content_hash(lesson)
    db.commit()
    return lesson, lessons[1]


@pytest.mark.parametrize(("old", "new", "expected"), [
    pytest.param(["## A\n\none", "two"], ["short", "## A one", "two"],
                 ["doc_p0002", "other_p0001", "doc_p0001"], id="earlier-text-added"),
    pytest.param(["one", "two three"], ["one", "two", "three"],
                 ["doc_p0001", "doc_p0002", "other_p0001", "doc_p0000"], id="split"),
    pytest.param(["one", "two"], ["one two"], ["doc_p0000", "other_p0001"], id="joined"),
    pytest.param(["one", "two"], ["one"], ["other_p0001", "doc_p0000"], id="removed"),
    pytest.param(["|---|---|", "two"], ["two", "| a | b |\n|---|---|"],
                 ["doc_p0000", "other_p0001"], id="empty-table-dropped"),
    pytest.param(["two", "same", "gone"], ["same", "two"],
                 ["doc_p0000", "other_p0001", "doc_p0001"], id="order-changed"),
    pytest.param(["2 blocks", "two"], ["hash 81", "2 blocks", "two"],
                 ["doc_p0002", "other_p0001", "doc_p0001"], id="same-words-across-passages"),
    pytest.param(["2 blocks", "two"], ["wait 12 blocks", "2 blocks", "two"],
                 ["doc_p0002", "other_p0001", "doc_p0001"], id="same-words-inside-a-passage"),
    pytest.param(["one", "two"], ["new " * 100_000, "one", "two"],
                 ["doc_p0002", "other_p0001", "doc_p0001"], id="much-text-added"),
    pytest.param(["same", "same"], ["new", "same", "same"],
                 ["doc_p0002", "other_p0001", "doc_p0001"], id="repeated-text"),
])
def test_sources_name_the_passages_that_hold_their_text_after_a_new_run(db, old, new, expected):
    lesson, other = _lesson_with_sources(db, old, ["doc_p0001", "other_p0001", "doc_p0000"])
    before = {s["chunk_id"]: s for s in json.loads(lesson.source_snapshot_json)}

    new_parents = [(f"doc_p{i:04d}", text) for i, text in enumerate(new)]
    move_sources(db, lesson.chapter.course_id, "doc", new_parents)
    db.commit()

    assert json.loads(lesson.source_refs_json) == expected
    snapshot = json.loads(lesson.source_snapshot_json)
    assert [s["chunk_id"] for s in snapshot] == expected
    assert before["other_p0001"] in snapshot
    assert {s["document_id"] for s in snapshot} == {i.split("_")[0] for i in expected}
    # Not generated again, and nothing else of the lesson changes.
    assert lesson.content_hash == compute_content_hash(lesson)
    assert (lesson.content, lesson.is_stale) == ("Content.", False)
    assert json.loads(other.source_refs_json) == ["other_p0001"]


def test_nothing_is_written_when_no_passage_moves(db):
    lesson, _ = _lesson_with_sources(db, ["one", "two"], ["doc_p0001"])

    new_parents = [("doc_p0000", "one"), ("doc_p0001", " two "), ("doc_p0002", "new")]
    move_sources(db, lesson.chapter.course_id, "doc", new_parents)

    assert not db.dirty


def test_a_lesson_to_generate_again_stays_so_when_its_sources_move(db):
    lesson, _ = _lesson_with_sources(db, ["one"], ["doc_p0000"])
    lesson.content_hash = "of an older prompt"

    move_sources(db, lesson.chapter.course_id, "doc", [("doc_p0000", "new"), ("doc_p0001", "one")])

    assert (lesson.content_hash, json.loads(lesson.source_refs_json)) == ("of an older prompt", ["doc_p0001"])


def test_passages_after_the_ten_thousandth_keep_the_document_order(db):
    lesson, _ = _lesson_with_sources(db, [f"text {i};" for i in range(10_002)], ["doc_p10001"])

    new_parents = [(f"doc_p{i + 1:04d}", f"text {i};") for i in range(10_002)]
    move_sources(db, lesson.chapter.course_id, "doc", new_parents)

    assert json.loads(lesson.source_refs_json) == ["doc_p10002"]


def test_a_repeated_passage_that_is_gone_does_not_cost_the_ones_after_it(db):
    lesson, _ = _lesson_with_sources(
        db, ["Exercise", "one", "two", "Exercise", "three"], [f"doc_p{i:04d}" for i in range(5)]
    )

    new = ["one", "two", "Exercise", "three"]
    new_parents = [(f"doc_p{i:04d}", t) for i, t in enumerate(new)]
    move_sources(db, lesson.chapter.course_id, "doc", new_parents)

    assert json.loads(lesson.source_refs_json) == ["doc_p0002", "doc_p0000", "doc_p0001", "doc_p0003"]


def test_lessons_of_other_courses_are_not_touched(db):
    lesson, _ = _lesson_with_sources(db, ["one"], ["doc_p0000"])

    move_sources(db, "another course", "doc", [("doc_p0000", "new"), ("doc_p0001", "one")])

    assert json.loads(lesson.source_refs_json) == ["doc_p0000"]


def test_a_changed_document_flags_no_outline_in_a_course_without_one(db):
    course = Course(title="Empty course", section=Section(title="S"))
    db.add(course)
    db.flush()
    db.add(CourseDocument(id="doc", course_id=course.id, filename="source.pdf", size=10))
    db.commit()

    assert mark_document_changed(db, "doc", "Source was deleted") == 0
    assert not course.outline_stale
