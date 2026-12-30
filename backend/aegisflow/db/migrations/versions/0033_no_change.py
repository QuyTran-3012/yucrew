"""Thêm mã lỗi khi agent không sửa file."""

from alembic import op

revision = "0033_no_change"
down_revision = "0032_drop_account_models"
branch_labels = None
depends_on = None

_OLD = (
    "'quota', 'auth', 'timeout', 'crash', 'test_fail', 'budget', "
    "'artifact_invalid', 'sandbox_violation', 'scope_violation', 'review_changes', "
    "'design_check_fail', 'qa_fail', 'design_drift', 'preview_unavailable', "
    "'environment_missing', 'security_blocked', 'stale_revision', 'reconciliation_required'"
)


def _constraint(kinds: str) -> None:
    op.execute("ALTER TABLE attempt DROP CONSTRAINT ck_attempt_error_kind")
    op.execute(f"ALTER TABLE attempt ADD CONSTRAINT ck_attempt_error_kind CHECK (error_kind IN ({kinds}))")


def upgrade() -> None:
    _constraint(_OLD + ", 'no_change'")


def downgrade() -> None:
    op.execute("UPDATE attempt SET error_kind = 'stale_revision' WHERE error_kind = 'no_change'")
    _constraint(_OLD)
