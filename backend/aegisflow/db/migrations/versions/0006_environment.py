"""Cho phép ghi nhận môi trường sandbox còn thiếu."""

from alembic import op

revision = "0006_environment"
down_revision = "0005_context"
branch_labels = None
depends_on = None

_KINDS = (
    "'quota', 'auth', 'timeout', 'crash', 'test_fail', 'budget', "
    "'artifact_invalid', 'sandbox_violation', 'scope_violation', 'review_changes', "
    "'design_check_fail', 'qa_fail', 'design_drift', 'preview_unavailable', "
    "'environment_missing', 'security_blocked', 'stale_revision', 'reconciliation_required'"
)
_OLD_KINDS = _KINDS.replace("'environment_missing', ", "")


def upgrade() -> None:
    connection = op.get_bind()
    connection.exec_driver_sql("ALTER TABLE attempt DROP CONSTRAINT ck_attempt_error_kind")
    connection.exec_driver_sql(
        f"ALTER TABLE attempt ADD CONSTRAINT ck_attempt_error_kind CHECK (error_kind IN ({_KINDS}))"
    )


def downgrade() -> None:
    connection = op.get_bind()
    if connection.exec_driver_sql(
        "SELECT EXISTS (SELECT 1 FROM attempt WHERE error_kind = 'environment_missing')"
    ).scalar():
        raise RuntimeError("cannot downgrade 0006_environment: attempt rows use environment_missing")
    connection.exec_driver_sql("ALTER TABLE attempt DROP CONSTRAINT ck_attempt_error_kind")
    connection.exec_driver_sql(
        f"ALTER TABLE attempt ADD CONSTRAINT ck_attempt_error_kind CHECK (error_kind IN ({_OLD_KINDS}))"
    )
