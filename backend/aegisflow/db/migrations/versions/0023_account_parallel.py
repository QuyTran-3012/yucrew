"""Giới hạn số stage chạy cùng một tài khoản."""

from alembic import op

revision = "0023_account_parallel"
down_revision = "0022_claude_login"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE runtime_account ADD COLUMN max_parallel integer NOT NULL DEFAULT 2")
    op.execute(
        "ALTER TABLE runtime_account ADD CONSTRAINT ck_runtime_account_max_parallel "
        "CHECK (max_parallel BETWEEN 1 AND 4)"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE runtime_account DROP COLUMN max_parallel")
