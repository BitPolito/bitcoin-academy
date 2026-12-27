"""Progress repository - data access for progress tracking."""
from datetime import datetime
from typing import Optional

from sqlalchemy import and_, case, func
from sqlalchemy.orm import Session

from app.db.models import (
    Chapter,
    ChapterTest,
    ChapterTestQuiz,
    Lesson,
    QuizAttempt,
    UserCourseProgress,
    UserLessonProgress,
)
from app.repositories.course_repo import STUDENT_VISIBLE


def get_lesson_progress(
    db: Session, user_id: str, lesson_id: str
) -> Optional[UserLessonProgress]:
    return (
        db.query(UserLessonProgress)
        .filter_by(user_id=user_id, lesson_id=lesson_id)
        .first()
    )


def upsert_lesson_progress(
    db: Session,
    user_id: str,
    lesson_id: str,
    status: str,
    score: Optional[int] = None,
) -> UserLessonProgress:
    record = get_lesson_progress(db, user_id, lesson_id)
    now = datetime.now().isoformat()
    if record is None:
        record = UserLessonProgress(
            user_id=user_id,
            lesson_id=lesson_id,
            status=status,
            last_activity=now,
            last_score=score,
        )
        db.add(record)
    else:
        record.status = status
        record.last_activity = now
        if score is not None:
            record.last_score = score
    db.commit()
    db.refresh(record)
    return record


def get_course_progress(
    db: Session, user_id: str, course_id: str
) -> Optional[UserCourseProgress]:
    return (
        db.query(UserCourseProgress)
        .filter_by(user_id=user_id, course_id=course_id)
        .first()
    )


def upsert_course_progress(
    db: Session,
    user_id: str,
    course_id: str,
    percent: int,
    status: str,
) -> UserCourseProgress:
    record = get_course_progress(db, user_id, course_id)
    now = datetime.now().isoformat()
    if record is None:
        record = UserCourseProgress(
            user_id=user_id,
            course_id=course_id,
            percent=percent,
            status=status,
            updated_at=now,
        )
        db.add(record)
    else:
        record.percent = percent
        record.status = status
        record.updated_at = now
    db.commit()
    db.refresh(record)
    return record


def count_lessons_in_course(db: Session, course_id: str) -> int:
    """Count the lessons students can see; drafts must not block completion."""
    return (
        db.query(func.count(Lesson.id))
        .join(Chapter, Lesson.chapter_id == Chapter.id)
        .filter(Chapter.course_id == course_id, *STUDENT_VISIBLE)
        .scalar()
        or 0
    )


def count_started_lessons(db: Session, user_id: str, course_id: str) -> int:
    """Count lessons that have any progress record (in_progress or completed)."""
    return (
        db.query(func.count(UserLessonProgress.lesson_id))
        .join(Lesson, UserLessonProgress.lesson_id == Lesson.id)
        .join(Chapter, Lesson.chapter_id == Chapter.id)
        .filter(
            Chapter.course_id == course_id,
            *STUDENT_VISIBLE,
            UserLessonProgress.user_id == user_id,
        )
        .scalar()
        or 0
    )


def get_completed_lesson_ids(db: Session, user_id: str, course_id: str) -> list[str]:
    rows = (
        db.query(UserLessonProgress.lesson_id)
        .join(Lesson, UserLessonProgress.lesson_id == Lesson.id)
        .join(Chapter, Lesson.chapter_id == Chapter.id)
        .filter(
            Chapter.course_id == course_id,
            *STUDENT_VISIBLE,
            UserLessonProgress.user_id == user_id,
            UserLessonProgress.status == "completed",
        )
        .all()
    )
    return [row[0] for row in rows]


def get_chapter_tests(
    db: Session, user_id: str, course_id: str
) -> list[tuple[str, str, Optional[int]]]:
    """Id and title of each published chapter that has a test, with the user's best passing score.

    A pass on an earlier version of the test counts: a new version must not take it away.
    """
    rows = (
        db.query(
            Chapter.id,
            Chapter.title,
            func.max(case((QuizAttempt.passed.is_(True), QuizAttempt.score_pct))),
        )
        .join(ChapterTest, ChapterTest.chapter_id == Chapter.id)
        .join(ChapterTestQuiz, ChapterTestQuiz.chapter_test_id == ChapterTest.id)
        .outerjoin(
            QuizAttempt,
            and_(QuizAttempt.quiz_id == ChapterTestQuiz.quiz_id, QuizAttempt.user_id == user_id),
        )
        .filter(Chapter.course_id == course_id, Chapter.status == "published")
        .group_by(Chapter.id, Chapter.title, Chapter.order_index)
        .order_by(Chapter.order_index)
        .all()
    )
    return [(chapter_id, title, score) for chapter_id, title, score in rows]
