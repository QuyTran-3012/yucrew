"""Cài đặt chế độ chạy và biên nhận theo dịch vụ."""

import sqlalchemy as sa
from alembic import op

revision = "0046_setup_pages"
down_revision = "0045_system_design"
branch_labels = None
depends_on = None


def _constraints(*, extended: bool) -> None:
    op.drop_constraint(op.f("ck_safe_setting_key"), "safe_setting", type_="check")
    keys = (
        "'timezone', 'language', 'dependencies', 'knowledge', 'previews', "
        "'manager_fix', 'password_login', 'code_map_prompt', 'code_map_prompt_tokens'"
    )
    if extended:
        keys += ", 'execution', 'github', 'merge', 'bootstrap'"
    op.create_check_constraint(op.f("ck_safe_setting_key"), "safe_setting", f"key IN ({keys})")
    op.drop_constraint(op.f("ck_system_command_action"), "system_command", type_="check")
    actions = "'check', 'restart', 'stop', 'start', 'logs', 'cleanup_list', 'cleanup'"
    if extended:
        actions += ", 'certify', 'backup', 'backup_check'"
    op.create_check_constraint(op.f("ck_system_command_action"), "system_command", f"action IN ({actions})")


def upgrade() -> None:
    _constraints(extended=True)
    op.create_table(
        "settings_applied",
        sa.Column("service", sa.Text(), primary_key=True),
        sa.Column("revision", sa.BigInteger(), nullable=False),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "service IN ('api', 'worker', 'preview')", name=op.f("ck_settings_applied_service")
        ),
        sa.CheckConstraint("revision >= 0", name=op.f("ck_settings_applied_revision")),
    )


def downgrade() -> None:
    op.drop_table("settings_applied")
    op.execute("DELETE FROM safe_setting WHERE key IN ('execution', 'github', 'merge', 'bootstrap')")
    op.execute("DELETE FROM system_command WHERE action IN ('certify', 'backup', 'backup_check')")
    _constraints(extended=False)
