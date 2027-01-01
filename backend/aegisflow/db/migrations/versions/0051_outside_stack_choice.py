"""Ghim lựa chọn stack ngoài Library vào kế hoạch."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0051_outside_stack_choice"
down_revision = "0050_plan_design_bundle"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("request", sa.Column("outside_stack_choice", JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("request", "outside_stack_choice")
