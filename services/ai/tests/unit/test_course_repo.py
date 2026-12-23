"""Course lookups: new, deleted and partially updated courses, and lesson order."""
import pytest

from app.db.models import Chapter, Course, Lesson, Section
from app.services import course_service


def test_courses_created_by_users_share_one_section(db):
    first = course_service.create_course(db, "One", "About one")
    second = course_service.create_course(db, "Two")

    assert (first.title, first.description, second.description) == ("One", "About one", None)
    assert first.section_id == second.section_id
    assert db.query(Section).count() == 1


def test_a_deleted_course_cannot_be_listed_opened_edited_or_deleted_again(db):
    kept, deleted = (course_service.create_course(db, title) for title in ("Kept", "Deleted"))
    assert course_service.delete_course(db, deleted.id) is not None

    courses, _ = course_service.list_courses_page(db, after_id=None, limit=10)
    assert [course.id for course in courses] == [kept.id]
    assert course_service.get_course(db, deleted.id) is None
    assert course_service.update_course(db, deleted.id, title="Back") is None
    assert course_service.delete_course(db, deleted.id) is None


def test_deleted_courses_do_not_leave_gaps_in_a_page(db):
    db.add(Section(id="s", title="S"))
    db.add_all([Course(id=f"c{n}", section_id="s", title=f"c{n}", is_active=n % 2 == 0) for n in range(6)])
    db.commit()

    first, cursor = course_service.list_courses_page(db, after_id=None, limit=2)
    last, end = course_service.list_courses_page(db, after_id="c2", limit=2)

    assert ([c.id for c in first], cursor is not None) == (["c0", "c2"], True)
    assert ([c.id for c in last], end) == (["c4"], None)


@pytest.mark.parametrize("fields, expected", [
    ({"title": "New"}, ("New", "Old text")),
    ({"description": None}, ("Old", None)),
    ({"title": None}, ("Old", "Old text")),
])
def test_an_update_changes_only_the_fields_given(db, fields, expected):
    course = course_service.create_course(db, "Old", "Old text")
    updated = course_service.update_course(db, course.id, **fields)
    assert (updated.title, updated.description) == expected


def test_lessons_follow_chapter_then_lesson_order(db):
    course = course_service.create_course(db, "Course")
    for chapter, index, status in (("second", 1, "published"), ("first", 0, "published"), ("draft", 2, "draft")):
        db.add(Chapter(id=chapter, course_id=course.id, title=chapter, order_index=index, status=status))
        db.flush()
        for n in (1, 0):
            db.add(Lesson(id=f"{chapter}-{n}", chapter_id=chapter, title="L", content="", order_index=n,
                          status="published"))
    db.commit()

    published = ["first-0", "first-1", "second-0", "second-1"]
    assert [ls.id for ls in course_service.get_course_lessons(db, course.id)] == [
        *published, "draft-0", "draft-1"]
    assert [ls.id for ls in course_service.get_course_lessons(db, course.id, published_only=True)] == published
