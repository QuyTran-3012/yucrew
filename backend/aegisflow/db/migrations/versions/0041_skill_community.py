"""Lưu trạng thái bài viết cộng đồng riêng với phiếu skill."""

from alembic import op

revision = "0041_skill_community"
down_revision = "0040_plan_refinement"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE skill_search ADD COLUMN community JSONB NOT NULL "
        "DEFAULT jsonb_build_object('state', 'idle', 'code', NULL, 'items', jsonb_build_array())"
    )
    op.execute("ALTER TABLE skill_search ADD COLUMN community_owner TEXT")
    op.execute("ALTER TABLE skill_search ADD COLUMN community_expires_at TIMESTAMPTZ")
    op.execute("ALTER TABLE skill_search ADD COLUMN community_fence INTEGER NOT NULL DEFAULT 0")
    op.execute("ALTER TABLE skill_search ADD COLUMN community_attempts INTEGER NOT NULL DEFAULT 0")


def downgrade() -> None:
    for column in (
        "community_attempts",
        "community_fence",
        "community_expires_at",
        "community_owner",
        "community",
    ):
        op.drop_column("skill_search", column)
