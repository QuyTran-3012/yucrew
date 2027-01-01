"""Cho phép chủ sở hữu chỉnh cấu hình bản đồ mã."""

from alembic import op

revision = "0044_code_map_settings"
down_revision = "0043_code_graph"
branch_labels = None
depends_on = None


def _constraint(extra: str) -> None:
    op.execute("ALTER TABLE safe_setting DROP CONSTRAINT ck_safe_setting_key")
    op.execute(
        "ALTER TABLE safe_setting ADD CONSTRAINT ck_safe_setting_key CHECK "
        "(key IN ('timezone', 'language', 'dependencies', 'knowledge', 'previews', "
        f"'manager_fix', 'password_login'{extra}))"
    )


def upgrade() -> None:
    _constraint(", 'code_map_prompt', 'code_map_prompt_tokens'")


def downgrade() -> None:
    op.execute("DELETE FROM safe_setting WHERE key IN ('code_map_prompt', 'code_map_prompt_tokens')")
    _constraint("")
