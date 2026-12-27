"""Progress service - business logic for progress tracking and badge awarding."""
from datetime import datetime
from typing import List, Optional

from sqlalchemy.orm import Session

from app.db.models import Badge, UserBadge
from app.repositories import badge_repo
from app.repositories import progress_repo
from app.schemas.progress_schemas import (
    BadgeResponse,
    ChapterTestProgress,
    CourseProgressResponse,
    LessonProgressResponse,
    ProgressUpdateResult,
)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _to_lesson_response(record) -> LessonProgressResponse:
    last_activity = record.last_activity
    if hasattr(last_activity, "isoformat"):
        last_activity = last_activity.isoformat()
    return LessonProgressResponse(
        lesson_id=record.lesson_id,
        status=record.status,
        last_activity=str(last_activity),
        last_score=record.last_score,
    )


def _to_badge_response(badge: Badge) -> BadgeResponse:
    return BadgeResponse(
        id=badge.id,
        slug=badge.slug,
        name=badge.name,
        description=badge.description,
        icon=badge.icon,
    )


def _try_award(
    db: Session,
    user_id: str,
    slug: str,
    context_id: Optional[str],
) -> Optional[BadgeResponse]:
    """Award badge with slug to user if not already earned. Returns BadgeResponse or None."""
    badge = badge_repo.get_badge_by_slug(db, slug)
    if badge is None:
        return None
    if badge_repo.has_user_badge(db, user_id, badge.id):
        return None
    badge_repo.award_badge(db, user_id, badge.id, context_id)
    return _to_badge_response(badge)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def update_lesson_progress(
    db: Session,
    user_id: str,
    lesson_id: str,
    course_id: str,
    status: str,
    score: Optional[int] = None,
) -> ProgressUpdateResult:
    """Update lesson progress and recalculate course progress.

    Awards badges when:
    - A lesson is completed for the first time (lesson_complete badge).
    - All lessons in the course are completed (course_complete badge).
    """
    # 1. Upsert lesson progress
    lesson_record = progress_repo.upsert_lesson_progress(
        db, user_id, lesson_id, status, score
    )

    # 2. Recalculate course progress
    progress = get_course_progress(db, user_id, course_id)
    record = progress_repo.upsert_course_progress(
        db, user_id, course_id, progress.percent, progress.status
    )
    progress.updated_at = record.updated_at

    # 3. Badge awarding
    new_badges: List[BadgeResponse] = []

    if status == "completed":
        awarded = _try_award(db, user_id, "lesson_complete", lesson_id)
        if awarded:
            new_badges.append(awarded)

    if progress.percent == 100:
        awarded = _try_award(db, user_id, "course_complete", course_id)
        if awarded:
            new_badges.append(awarded)

    return ProgressUpdateResult(
        lesson_progress=_to_lesson_response(lesson_record),
        course_progress=progress,
        new_badges=new_badges,
    )


def get_course_progress(
    db: Session, user_id: str, course_id: str
) -> CourseProgressResponse:
    """Return course progress computed from the current lessons.

    The stored percent is only as recent as the student's last update: adding or
    unpublishing a lesson does not touch it, so it is never used here.
    """
    lesson_count = progress_repo.count_lessons_in_course(db, course_id)
    completed_ids = progress_repo.get_completed_lesson_ids(db, user_id, course_id)
    percent = len(completed_ids) * 100 // lesson_count if lesson_count else 0

    if percent == 100:
        status = "completed"
    elif progress_repo.count_started_lessons(db, user_id, course_id) > 0:
        status = "in_progress"
    else:
        status = "not_started"

    record = progress_repo.get_course_progress(db, user_id, course_id)
    return CourseProgressResponse(
        course_id=course_id,
        percent=percent,
        status=status,
        lesson_count=lesson_count,
        completed_count=len(completed_ids),
        updated_at=record.updated_at if record else datetime.now().isoformat(),
        completed_lesson_ids=completed_ids,
        chapter_tests=[
            ChapterTestProgress(chapter_id=chapter_id, title=title, score=score)
            for chapter_id, title, score in progress_repo.get_chapter_tests(db, user_id, course_id)
        ],
    )


def list_badges(db: Session) -> List[BadgeResponse]:
    return [_to_badge_response(b) for b in badge_repo.get_all_badges(db)]


def get_user_badges(db: Session, user_id: str) -> List[dict]:
    user_badges: List[UserBadge] = badge_repo.get_user_badges(db, user_id)
    result = []
    for ub in user_badges:
        raw_earned_at = ub.earned_at
        earned_at_str = raw_earned_at.isoformat() if hasattr(raw_earned_at, "isoformat") else str(raw_earned_at)
        result.append({
            "id": ub.id,
            "badge": _to_badge_response(ub.badge),
            "earned_at": earned_at_str,
            "context_id": ub.context_id,
        })
    return result
