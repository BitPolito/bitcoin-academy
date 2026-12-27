"""Course repository - data access for course aggregate."""
from typing import Any, Dict, List, Optional

from sqlalchemy import ColumnElement, or_, select, true
from sqlalchemy.orm import Session

from app.db.models import Chapter, Course, Enrolment, Lesson, Section

_DEFAULT_SECTION_TITLE = "User Courses"


def delete_quizzes_cascade(db: Session, quiz_ids: List[str]) -> None:
    """Delete quizzes with their questions, attempts and chapter test links.

    Does NOT commit — the caller owns the transaction boundary.
    """
    from app.db.models import (
        AttemptAnswer,
        ChapterTestQuiz,
        OptionChoice,
        Question,
        Quiz,
        QuizAttempt,
    )

    if not quiz_ids:
        return

    question_ids = [
        row.id for row in db.query(Question.id).filter(Question.quiz_id.in_(quiz_ids)).all()
    ]
    attempt_ids = [
        row.id for row in db.query(QuizAttempt.id).filter(QuizAttempt.quiz_id.in_(quiz_ids)).all()
    ]
    for model, column, ids in (
        (AttemptAnswer, AttemptAnswer.attempt_id, attempt_ids),
        (QuizAttempt, QuizAttempt.id, attempt_ids),
        (OptionChoice, OptionChoice.question_id, question_ids),
        (Question, Question.id, question_ids),
        (ChapterTestQuiz, ChapterTestQuiz.quiz_id, quiz_ids),
        (Quiz, Quiz.id, quiz_ids),
    ):
        db.query(model).filter(column.in_(ids)).delete(synchronize_session=False)


def delete_lessons_cascade(db: Session, lesson_ids: List[str]) -> None:
    """Delete lessons and everything that references them.

    No foreign key has ON DELETE, so children go first: on Postgres a missed
    one fails the whole request.
    Does NOT commit — the caller owns the transaction boundary.
    """
    from app.db.models import Quiz, UserLessonProgress

    if not lesson_ids:
        return
    db.flush()  # a change that waits in the session cannot be written after the deletion

    delete_quizzes_cascade(
        db, [row.id for row in db.query(Quiz.id).filter(Quiz.lesson_id.in_(lesson_ids)).all()]
    )
    db.query(UserLessonProgress).filter(
        UserLessonProgress.lesson_id.in_(lesson_ids)
    ).delete(synchronize_session=False)
    db.query(Lesson).filter(Lesson.id.in_(lesson_ids)).delete(
        synchronize_session=False
    )
    db.flush()


def delete_chapters_cascade(db: Session, chapter_ids: List[str]) -> None:
    """Delete chapters with their lessons, chapter tests and student progress.

    Lessons moved to another chapter before the call are kept.
    Does NOT commit — the caller owns the transaction boundary.
    """
    from app.db.models import ChapterTest, ChapterTestQuiz, UserChapterProgress

    db.flush()  # the session does not autoflush: write pending lesson moves first
    delete_lessons_cascade(
        db,
        [row.id for row in db.query(Lesson.id).filter(Lesson.chapter_id.in_(chapter_ids)).all()],
    )
    test_ids = [
        row.id for row in db.query(ChapterTest.id).filter(ChapterTest.chapter_id.in_(chapter_ids)).all()
    ]
    delete_quizzes_cascade(db, [
        row.quiz_id
        for row in db.query(ChapterTestQuiz.quiz_id)
        .filter(ChapterTestQuiz.chapter_test_id.in_(test_ids))
        .all()
    ])
    db.query(ChapterTest).filter(ChapterTest.id.in_(test_ids)).delete(synchronize_session=False)
    db.query(UserChapterProgress).filter(
        UserChapterProgress.chapter_id.in_(chapter_ids)
    ).delete(synchronize_session=False)
    db.query(Chapter).filter(Chapter.id.in_(chapter_ids)).delete(synchronize_session=False)


def _get_or_create_default_section(db: Session) -> str:
    section = db.query(Section).filter(Section.title == _DEFAULT_SECTION_TITLE).first()
    if section is None:
        section = Section(title=_DEFAULT_SECTION_TITLE)
        db.add(section)
        db.flush()
    return section.id


def create_course(
    db: Session, title: str, description: Optional[str] = None, owner_id: Optional[str] = None
) -> Course:
    section_id = _get_or_create_default_section(db)
    course = Course(title=title, description=description, section_id=section_id, owner_id=owner_id)
    db.add(course)
    db.commit()
    db.refresh(course)
    return course


def readable_by(user_id: str) -> ColumnElement[bool]:
    """The courses a user owns or is enrolled in."""
    enrolled = select(Enrolment.course_id).where(Enrolment.user_id == user_id)
    return or_(Course.owner_id == user_id, Course.id.in_(enrolled))


def get_courses_page(
    db: Session, *, after_id: str | None, limit: int, reader_id: str | None = None
) -> tuple[List[tuple[Course, bool]], bool]:
    """Courses, each with whether the user can read it.

    Pass `reader_id` to list only the courses that user owns or is enrolled in, and the open ones.
    """
    can_read = true() if reader_id is None else readable_by(reader_id)
    query = db.query(Course, can_read).filter(
        Course.is_active == True, or_(can_read, Course.access == "open")
    )
    if after_id is not None:
        query = query.filter(Course.id > after_id)
    rows = query.order_by(Course.id.asc()).limit(limit + 1).all()
    return [(course, bool(readable)) for course, readable in rows[:limit]], len(rows) > limit


def get_course_by_id(db: Session, course_id: str) -> Optional[Course]:
    return db.query(Course).filter(Course.id == course_id, Course.is_active == True).first()


# What students can see: published lessons in published chapters.
STUDENT_VISIBLE = (Chapter.status == "published", Lesson.status == "published")


def get_lessons_by_course_id(db: Session, course_id: str, published_only: bool = False) -> List[Lesson]:
    query = (
        db.query(Lesson)
        .join(Chapter, Lesson.chapter_id == Chapter.id)
        .filter(Chapter.course_id == course_id)
    )
    if published_only:
        query = query.filter(*STUDENT_VISIBLE)
    return query.order_by(Chapter.order_index, Lesson.order_index).all()


def get_lesson_by_id(db: Session, lesson_id: str) -> Optional[Lesson]:
    return db.query(Lesson).filter(Lesson.id == lesson_id).first()


_UNSET: Any = object()


def update_course(
    db: Session, course_id: str, title: Any = _UNSET, description: Any = _UNSET
) -> Optional[Course]:
    """Partial update: only fields explicitly passed by the caller are written,
    so a PATCH that omits ``description`` no longer clears it."""
    course = get_course_by_id(db, course_id)
    if course is None:
        return None
    if title is not _UNSET and title is not None:
        course.title = title
    if description is not _UNSET:
        course.description = description
    db.commit()
    db.refresh(course)
    return course


def delete_course_cascade(db: Session, course_id: str) -> Optional[Dict[str, int]]:
    """Delete every DB-owned child of a course, then soft-delete the course row.

    The course row itself stays soft-deleted (is_active=False) rather than
    hard-deleted: Certificate.course_id is a FK to course.id and certificates
    are revoked, not removed, so verification stays honest for anyone who
    kept a link — a hard course delete would either violate that FK or force
    nulling course_id on historical certificates, losing provenance.

    Documents are NOT deleted here — document_service.delete_document handles
    their file/QVAC/chunk_parent side effects and is called per-document by
    the caller (course_service.delete_course) before this runs.

    Does NOT commit — the caller commits once, after this cascade, the
    document deletions, and certificate revocation all succeed, so a
    mid-operation failure rolls back the whole delete instead of leaving a
    course partially deleted (documents gone, chapters/lessons/quizzes
    still there, course still is_active=True).

    Returns None if the course doesn't exist, otherwise a dict of row counts
    deleted per entity, for the caller to report back to the client.
    """
    from app.db.models import (
        AttemptAnswer,
        ChapterTest,
        ChapterTestQuiz,
        GenerationRun,
        OptionChoice,
        Question,
        Quiz,
        QuizAttempt,
        StudySession,
        StudyTurn,
        UserChapterProgress,
        UserCourseProgress,
        UserLessonProgress,
    )

    course = db.query(Course).filter(Course.id == course_id).first()
    if course is None:
        return None

    chapter_ids = [c.id for c in db.query(Chapter.id).filter(Chapter.course_id == course_id).all()]
    lesson_ids = [
        row.id for row in db.query(Lesson.id).filter(Lesson.chapter_id.in_(chapter_ids)).all()
    ] if chapter_ids else []

    # Quizzes attached to this course at any scope: per-lesson, per-course
    # ad-hoc, and chapter tests (via the chapter_test_quiz join).
    chapter_test_ids = [
        row.id for row in db.query(ChapterTest.id).filter(ChapterTest.chapter_id.in_(chapter_ids)).all()
    ] if chapter_ids else []
    quiz_id_subq = (
        db.query(Quiz.id)
        .outerjoin(ChapterTestQuiz, ChapterTestQuiz.quiz_id == Quiz.id)
        .filter(
            or_(
                Quiz.course_id == course_id,
                Quiz.lesson_id.in_(lesson_ids),
                ChapterTestQuiz.chapter_test_id.in_(chapter_test_ids),
            )
        )
    )
    quiz_ids = [row.id for row in quiz_id_subq.all()]

    question_ids = [
        row.id for row in db.query(Question.id).filter(Question.quiz_id.in_(quiz_ids)).all()
    ] if quiz_ids else []
    attempt_ids = [
        row.id for row in db.query(QuizAttempt.id).filter(QuizAttempt.quiz_id.in_(quiz_ids)).all()
    ] if quiz_ids else []

    counts: Dict[str, int] = {}

    if attempt_ids:
        counts["attempt_answers"] = (
            db.query(AttemptAnswer).filter(AttemptAnswer.attempt_id.in_(attempt_ids)).delete(synchronize_session=False)
        )
        counts["quiz_attempts"] = (
            db.query(QuizAttempt).filter(QuizAttempt.id.in_(attempt_ids)).delete(synchronize_session=False)
        )
    if question_ids:
        counts["option_choices"] = (
            db.query(OptionChoice).filter(OptionChoice.question_id.in_(question_ids)).delete(synchronize_session=False)
        )
        counts["questions"] = (
            db.query(Question).filter(Question.id.in_(question_ids)).delete(synchronize_session=False)
        )
    if chapter_test_ids:
        counts["chapter_test_quiz_links"] = (
            db.query(ChapterTestQuiz).filter(ChapterTestQuiz.chapter_test_id.in_(chapter_test_ids)).delete(synchronize_session=False)
        )
        counts["chapter_tests"] = (
            db.query(ChapterTest).filter(ChapterTest.id.in_(chapter_test_ids)).delete(synchronize_session=False)
        )
    if quiz_ids:
        counts["quizzes"] = db.query(Quiz).filter(Quiz.id.in_(quiz_ids)).delete(synchronize_session=False)

    if lesson_ids:
        counts["lesson_progress"] = (
            db.query(UserLessonProgress).filter(UserLessonProgress.lesson_id.in_(lesson_ids)).delete(synchronize_session=False)
        )
        counts["lessons"] = db.query(Lesson).filter(Lesson.id.in_(lesson_ids)).delete(synchronize_session=False)
    if chapter_ids:
        counts["chapter_progress"] = (
            db.query(UserChapterProgress).filter(UserChapterProgress.chapter_id.in_(chapter_ids)).delete(synchronize_session=False)
        )
        counts["chapters"] = db.query(Chapter).filter(Chapter.id.in_(chapter_ids)).delete(synchronize_session=False)

    counts["course_progress"] = (
        db.query(UserCourseProgress).filter(UserCourseProgress.course_id == course_id).delete(synchronize_session=False)
    )
    counts["enrolments"] = (
        db.query(Enrolment).filter(Enrolment.course_id == course_id).delete(synchronize_session=False)
    )
    sessions = db.query(StudySession.id).filter(StudySession.course_id == course_id)
    db.query(StudyTurn).filter(StudyTurn.session_id.in_(sessions)).delete(synchronize_session=False)
    counts["study_sessions"] = (
        db.query(StudySession).filter(StudySession.course_id == course_id).delete(synchronize_session=False)
    )
    counts["generation_runs"] = (
        db.query(GenerationRun).filter(GenerationRun.course_id == course_id).delete(synchronize_session=False)
    )

    course.is_active = False
    return counts
