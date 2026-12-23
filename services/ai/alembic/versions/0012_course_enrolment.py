"""add course_enrolment and who can enrol in a course

Students who already have progress, attempts or a certificate in a course are
enrolled in it, so that they can still read it. Deleted courses are left out,
and so are owners, instructors and admins, who read a course without an
enrolment. Existing courses start as private.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-23
"""
from datetime import datetime, timezone

from alembic import op
import sqlalchemy as sa

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

_ENROL_EXISTING_STUDENTS = """
INSERT INTO course_enrolment (user_id, course_id, enrolled_at)
SELECT seen.user_id, seen.course_id, :now
FROM (
    SELECT user_id, course_id FROM user_course_progress
    UNION
    SELECT user_id, course_id FROM certificate
    UNION
    SELECT p.user_id, c.course_id FROM user_chapter_progress p JOIN chapter c ON c.id = p.chapter_id
    UNION
    SELECT p.user_id, c.course_id FROM user_lesson_progress p
        JOIN lesson l ON l.id = p.lesson_id JOIN chapter c ON c.id = l.chapter_id
    UNION
    SELECT a.user_id, q.course_id FROM quiz_attempt a JOIN quiz q ON q.id = a.quiz_id
    UNION
    SELECT a.user_id, c.course_id FROM quiz_attempt a JOIN quiz q ON q.id = a.quiz_id
        JOIN lesson l ON l.id = q.lesson_id JOIN chapter c ON c.id = l.chapter_id
    UNION
    SELECT a.user_id, c.course_id FROM quiz_attempt a
        JOIN chapter_test_quiz tq ON tq.quiz_id = a.quiz_id
        JOIN chapter_test t ON t.id = tq.chapter_test_id JOIN chapter c ON c.id = t.chapter_id
) AS seen
JOIN app_user ON app_user.id = seen.user_id
JOIN course ON course.id = seen.course_id
WHERE course.is_active AND app_user.role NOT IN ('instructor', 'admin')
    AND (course.owner_id IS NULL OR course.owner_id <> seen.user_id)
"""


def upgrade() -> None:
    op.add_column(
        "course", sa.Column("access", sa.String(), nullable=False, server_default="private")
    )
    op.add_column("course", sa.Column("join_code", sa.String(), nullable=True))
    op.create_index("ix_course_join_code", "course", ["join_code"], unique=True)
    op.create_table(
        "course_enrolment",
        sa.Column("user_id", sa.String(), primary_key=True),
        sa.Column("course_id", sa.String(), primary_key=True),
        sa.Column("enrolled_at", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["app_user.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["course_id"], ["course.id"], ondelete="CASCADE"),
    )
    op.get_bind().execute(
        sa.text(_ENROL_EXISTING_STUDENTS), {"now": datetime.now(timezone.utc).isoformat()}
    )


def downgrade() -> None:
    op.drop_table("course_enrolment")
    op.drop_index("ix_course_join_code", table_name="course")
    op.drop_column("course", "join_code")
    op.drop_column("course", "access")
