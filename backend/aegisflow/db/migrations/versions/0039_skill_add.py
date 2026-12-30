"""Lưu ứng viên đang chờ đọc."""

from alembic import op

revision = "0039_skill_add"
down_revision = "0038_manager_question"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE skill_search ADD COLUMN reading_candidate TEXT, "
        "ADD COLUMN reading_key TEXT, ADD COLUMN deliveries JSONB"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE skill_search DROP COLUMN deliveries, DROP COLUMN reading_key, "
        "DROP COLUMN reading_candidate"
    )
