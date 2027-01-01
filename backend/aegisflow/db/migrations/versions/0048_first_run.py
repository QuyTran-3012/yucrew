"""Lưu tiến độ của màn hướng dẫn lần đầu."""

from alembic import op

revision = "0048_first_run"
down_revision = "0047_bootstrap_token"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint(op.f("ck_safe_setting_key"), "safe_setting", type_="check")
    op.create_check_constraint(
        op.f("ck_safe_setting_key"),
        "safe_setting",
        "key IN ('timezone', 'language', 'dependencies', 'knowledge', 'previews', 'manager_fix', "
        "'password_login', 'code_map_prompt', 'code_map_prompt_tokens', 'execution', 'github', "
        "'merge', 'bootstrap', 'first_run')",
    )


def downgrade() -> None:
    op.execute("DELETE FROM safe_setting WHERE key = 'first_run'")
    op.drop_constraint(op.f("ck_safe_setting_key"), "safe_setting", type_="check")
    op.create_check_constraint(
        op.f("ck_safe_setting_key"),
        "safe_setting",
        "key IN ('timezone', 'language', 'dependencies', 'knowledge', 'previews', 'manager_fix', "
        "'password_login', 'code_map_prompt', 'code_map_prompt_tokens', 'execution', 'github', "
        "'merge', 'bootstrap')",
    )
