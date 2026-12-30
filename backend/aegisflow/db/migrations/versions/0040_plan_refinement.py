"""Chứng cứ chia nhỏ chỉ do bộ điều phối ghi."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0040_plan_refinement"
down_revision = "0039_skill_add"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("plan", sa.Column("derived_from", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("plan", "derived_from")
