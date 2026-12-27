"""Manual outline edits: every action, ordering, course isolation, and cleanup."""
import pytest

from app.core.errors import NotFoundError, ValidationError_
from app.db.models import (
    Chapter,
    ChapterTest,
    ChapterTestQuiz,
    Course,
    Lesson,
    OptionChoice,
    Question,
    QuestionType,
    Quiz,
    QuizAttempt,
    QuizScope,
    Section,
    UserChapterProgress,
    UserLessonProgress,
)
from app.schemas.outline_schemas import OutlineActionBody
from app.services.outline_edit_service import apply_action
from tests.conftest import make_user

pytestmark = pytest.mark.usefixtures("enforce_foreign_keys")


def _course(db, prefix: str, lessons_per_chapter: list[int]) -> Course:
    """Course with readable IDs: chapters '<prefix>1', lessons '<prefix>1.1'."""
    course = Course(id=prefix, title=prefix, section=Section(title=prefix))
    db.add(course)
    db.flush()
    for c, count in enumerate(lessons_per_chapter, start=1):
        db.add(Chapter(id=f"{prefix}{c}", course_id=course.id, title=f"{prefix}{c}",
                       order_index=c - 1, status="draft"))
        db.flush()
        for n in range(1, count + 1):
            db.add(Lesson(id=f"{prefix}{c}.{n}", chapter_id=f"{prefix}{c}", title=f"{prefix}{c}.{n}",
                          content="Body", order_index=n - 1, status="draft"))
    db.commit()
    return course


def _apply(db, action: str, **fields) -> None:
    apply_action(db, "a", OutlineActionBody(action=action, **fields))
    db.expire_all()


def _layout(db, course_id: str = "a") -> list[tuple[int, str, list[tuple[int, str]]]]:
    """The outline as stored: (index, chapter title, [(index, lesson title)])."""
    return [
        (ch.order_index, ch.title,
         [(ls.order_index, ls.title) for ls in sorted(ch.lessons, key=lambda row: row.order_index)])
        for ch in db.query(Chapter).filter_by(course_id=course_id).order_by(Chapter.order_index)
    ]


def _add_chapter_history(db, chapter_id: str) -> None:
    """A chapter test a student attempted, plus chapter and lesson progress."""
    user = make_user(db)
    db.add(Quiz(id="test-quiz", scope=QuizScope.CHAPTER_TEST, title="Test"))
    db.add(ChapterTest(id="test", chapter_id=chapter_id, title="Test"))
    db.flush()
    db.add(ChapterTestQuiz(chapter_test_id="test", quiz_id="test-quiz", order_index=0))
    db.add(Question(id="q", quiz_id="test-quiz", qtype=QuestionType.MCQ, prompt="?", order_index=0))
    db.flush()
    db.add(OptionChoice(question_id="q", label="A) x", is_correct=True))
    db.add(QuizAttempt(quiz_id="test-quiz", user_id=user.id))
    db.add(UserChapterProgress(user_id=user.id, chapter_id=chapter_id))
    db.add(UserLessonProgress(user_id=user.id, lesson_id=f"{chapter_id}.1"))
    db.commit()


def _assert_no_chapter_history(db) -> None:
    for model in (ChapterTest, ChapterTestQuiz, Quiz, Question, OptionChoice, QuizAttempt,
                  UserChapterProgress):
        assert db.query(model).count() == 0, model.__name__


# ---------------------------------------------------------------------------
# Order and numbering
# ---------------------------------------------------------------------------

def test_created_items_are_appended_and_marked_as_human_edits(db):
    _course(db, "a", [1])
    _apply(db, "create_chapter")
    _apply(db, "create_lesson", chapter_id="a1", title="Extra", description="Why")

    assert _layout(db) == [(0, "a1", [(0, "a1.1"), (1, "Extra")]), (1, "New chapter", [])]
    extra = db.query(Lesson).filter_by(title="Extra").one()
    assert (extra.description, extra.status, extra.is_human_modified) == ("Why", "draft", True)


def test_rename_changes_only_the_fields_given(db):
    _course(db, "a", [1])
    _apply(db, "rename_chapter", chapter_id="a1", description="About")
    _apply(db, "rename_lesson", lesson_id="a1.1", title="Renamed")

    chapter, lesson = db.get(Chapter, "a1"), db.get(Lesson, "a1.1")
    assert (chapter.title, chapter.description) == ("a1", "About")
    assert (lesson.title, lesson.content) == ("Renamed", "Body")
    assert chapter.is_human_modified and lesson.is_human_modified


def test_move_lesson_closes_the_gap_it_leaves(db):
    _course(db, "a", [3, 1])
    _apply(db, "move_lesson", lesson_id="a1.1", target_chapter_id="a2")

    assert _layout(db) == [
        (0, "a1", [(0, "a1.2"), (1, "a1.3")]),
        (1, "a2", [(0, "a2.1"), (1, "a1.1")]),
    ]


def test_split_renumbers_both_chapters_from_zero(db):
    _course(db, "a", [4, 1])
    _apply(db, "split_chapter", chapter_id="a1", lesson_ids=["a1.4", "a1.2"], title="New")

    assert _layout(db) == [
        (0, "a1", [(0, "a1.1"), (1, "a1.3")]),
        (1, "New", [(0, "a1.2"), (1, "a1.4")]),
        (2, "a2", [(0, "a2.1")]),
    ]


@pytest.mark.parametrize("lesson_ids", [[], ["a1.1", "a1.2"], ["b1.1"]])
def test_split_needs_some_but_not_all_lessons_of_the_chapter(db, lesson_ids):
    _course(db, "a", [2])
    _course(db, "b", [1])
    with pytest.raises(ValidationError_):
        _apply(db, "split_chapter", chapter_id="a1", lesson_ids=lesson_ids)


def test_merge_appends_lessons_in_order_and_renumbers_chapters(db):
    _course(db, "a", [2, 1, 1])
    _apply(db, "merge_chapters", chapter_id="a1", target_chapter_id="a2")

    assert _layout(db) == [
        (0, "a2", [(0, "a2.1"), (1, "a1.1"), (2, "a1.2")]),
        (1, "a3", [(0, "a3.1")]),
    ]


def test_delete_lesson_renumbers_the_rest(db):
    _course(db, "a", [3])
    _apply(db, "delete_lesson", lesson_id="a1.2")
    assert _layout(db) == [(0, "a1", [(0, "a1.1"), (1, "a1.3")])]


def test_delete_chapter_can_hand_its_lessons_to_another_chapter(db):
    _course(db, "a", [2, 1, 1])
    _apply(db, "delete_chapter", chapter_id="a1", target_chapter_id="a3")

    assert _layout(db) == [
        (0, "a2", [(0, "a2.1")]),
        (1, "a3", [(0, "a3.1"), (1, "a1.1"), (2, "a1.2")]),
    ]
    assert db.get(Lesson, "a1.1").content == "Body"


def test_delete_empty_chapter_needs_no_confirmation(db):
    _course(db, "a", [0, 1])
    _apply(db, "delete_chapter", chapter_id="a1")
    assert _layout(db) == [(0, "a2", [(0, "a2.1")])]


# ---------------------------------------------------------------------------
# Chapters that students already used
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("fields", [
    {"action": "delete_chapter", "delete_lessons": True},
    {"action": "delete_chapter", "target_chapter_id": "a2"},
    {"action": "merge_chapters", "target_chapter_id": "a2"},
])
def test_removing_a_chapter_with_a_test_and_progress(db, fields):
    _course(db, "a", [1, 1])
    _add_chapter_history(db, "a1")

    _apply(db, chapter_id="a1", **fields)

    assert db.get(Chapter, "a1") is None
    _assert_no_chapter_history(db)


# ---------------------------------------------------------------------------
# Course isolation
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("fields", [
    {"action": "create_lesson", "chapter_id": "b1"},
    {"action": "rename_chapter", "chapter_id": "b1", "title": "x"},
    {"action": "rename_lesson", "lesson_id": "b1.1", "title": "x"},
    {"action": "reorder_lessons", "chapter_id": "b1", "ordered_ids": ["b1.1"]},
    {"action": "move_lesson", "lesson_id": "b1.1", "target_chapter_id": "a1"},
    {"action": "move_lesson", "lesson_id": "a1.1", "target_chapter_id": "b1"},
    {"action": "merge_chapters", "chapter_id": "a1", "target_chapter_id": "b1"},
    {"action": "split_chapter", "chapter_id": "b1", "lesson_ids": ["b1.1"]},
    {"action": "delete_chapter", "chapter_id": "b1", "delete_lessons": True},
    {"action": "delete_chapter", "chapter_id": "a1", "target_chapter_id": "b1"},
    {"action": "delete_lesson", "lesson_id": "b1.1"},
    {"action": "accept_stale", "chapter_id": "b1"},
    {"action": "accept_stale", "lesson_id": "b1.1"},
])
def test_ids_from_another_course_are_not_found(db, fields):
    _course(db, "a", [1])
    _course(db, "b", [2])
    before = _layout(db, "a"), _layout(db, "b")

    with pytest.raises(NotFoundError):
        _apply(db, **fields)

    db.rollback()
    assert (_layout(db, "a"), _layout(db, "b")) == before


def test_reorder_rejects_a_chapter_of_another_course(db):
    _course(db, "a", [0, 0])
    _course(db, "b", [0])
    with pytest.raises(ValidationError_):
        _apply(db, "reorder_chapters", ordered_ids=["a1", "b1"])


@pytest.mark.parametrize("action", ["merge_chapters", "delete_chapter"])
def test_a_chapter_cannot_receive_its_own_lessons(db, action):
    _course(db, "a", [1])
    with pytest.raises(ValidationError_):
        _apply(db, action, chapter_id="a1", target_chapter_id="a1")


# ---------------------------------------------------------------------------
# Accepting stale content
# ---------------------------------------------------------------------------

def _mark_stale(db, *lesson_ids: str) -> None:
    course = db.get(Course, "a")
    course.outline_stale = True
    course.outline_stale_reason = "changed"
    for lesson_id in lesson_ids:
        lesson = db.get(Lesson, lesson_id)
        lesson.is_stale = lesson.chapter.is_stale = True
    db.commit()


def test_accepting_a_chapter_accepts_its_lessons_only(db):
    _course(db, "a", [2, 1])
    _mark_stale(db, "a1.1", "a1.2", "a2.1")

    _apply(db, "accept_stale", chapter_id="a1")

    assert [ls.id for ls in db.query(Lesson).filter_by(is_stale=True)] == ["a2.1"]
    assert not db.get(Chapter, "a1").is_stale
    assert db.get(Course, "a").outline_stale, "a2 still has stale content"

    _apply(db, "accept_stale", chapter_id="a2")
    assert not db.get(Course, "a").outline_stale


def test_accepting_the_last_stale_lesson_clears_its_chapter(db):
    _course(db, "a", [2])
    _mark_stale(db, "a1.1", "a1.2")

    _apply(db, "accept_stale", lesson_id="a1.1")
    assert db.get(Chapter, "a1").is_stale

    _apply(db, "accept_stale", lesson_id="a1.2")
    assert not db.get(Chapter, "a1").is_stale


@pytest.mark.parametrize("fields", [
    {"action": "delete_lesson", "lesson_id": "a1.1"},
    {"action": "delete_chapter", "chapter_id": "a1", "delete_lessons": True},
])
def test_deleting_the_last_stale_lesson_clears_the_course_banner(db, fields):
    """The review page offers 'Accept' per lesson: with none left, a banner would stay forever."""
    _course(db, "a", [1, 1])
    _mark_stale(db, "a1.1")
    _apply(db, **fields)
    assert not db.get(Course, "a").outline_stale


def test_deleting_a_current_lesson_keeps_the_new_source_banner(db):
    _course(db, "a", [2])
    _mark_stale(db)
    _apply(db, "delete_lesson", lesson_id="a1.1")
    assert db.get(Course, "a").outline_stale


def test_accept_stale_needs_a_target(db):
    _course(db, "a", [1])
    with pytest.raises(ValidationError_):
        _apply(db, "accept_stale")
