"""add course.owner_id

Nullable: courses created before this migration have no owner and stay
manageable by admins and instructors only.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-14
"""
from alembic import op
import sqlalchemy as sa

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("course") as batch_op:
        batch_op.add_column(sa.Column("owner_id", sa.String(), nullable=True))
        batch_op.create_foreign_key(
            "fk_course_owner_id", "app_user", ["owner_id"], ["id"], ondelete="SET NULL"
        )


def downgrade() -> None:
    with op.batch_alter_table("course") as batch_op:
        batch_op.drop_constraint("fk_course_owner_id", type_="foreignkey")
        batch_op.drop_column("owner_id")
