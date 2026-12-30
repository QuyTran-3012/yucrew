"""Giới hạn một merge chưa rõ kết quả trên mỗi project."""

import sqlalchemy as sa
from alembic import op

revision = "0007_merge"
down_revision = "0006_environment"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "uq_external_operation_project_merge",
        "external_operation",
        ["project_id"],
        unique=True,
        postgresql_where=sa.text("kind = 'merge' AND status IN ('intended', 'unknown')"),
    )


def downgrade() -> None:
    op.drop_index("uq_external_operation_project_merge", table_name="external_operation")
