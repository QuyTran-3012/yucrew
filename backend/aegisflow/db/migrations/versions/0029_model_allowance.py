"""Lưu lựa chọn model được chủ tài khoản cho phép."""

from alembic import op

revision = "0029_model_allowance"
down_revision = "0028_outside_package"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE runtime_account_model ADD COLUMN allowed boolean NOT NULL DEFAULT false")
    op.execute("UPDATE runtime_account_model SET allowed = (status = 'available')")


def downgrade() -> None:
    op.execute("ALTER TABLE runtime_account_model DROP COLUMN allowed")
