"""Cho phép đăng nhập Claude Code do CLI quản lý."""

from alembic import op

revision = "0022_claude_login"
down_revision = "0021_library_scan"
branch_labels = None
depends_on = None


def _constraint(kinds: str) -> None:
    op.execute("ALTER TABLE runtime_account DROP CONSTRAINT ck_runtime_account_kind_provider")
    op.execute(
        "ALTER TABLE runtime_account ADD CONSTRAINT ck_runtime_account_kind_provider CHECK ("
        "kind IS NULL OR (provider = 'anthropic' AND kind IN (" + kinds + ")) "
        "OR (provider = 'openai' AND kind IN ('chatgpt','api_key')))"
    )


def upgrade() -> None:
    _constraint("'setup_token','api_key','claude_login'")


def downgrade() -> None:
    op.execute("""
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM runtime_account WHERE kind = 'claude_login') THEN
    RAISE EXCEPTION 'claude_login_accounts_exist';
  END IF;
END $$
""")
    _constraint("'setup_token','api_key'")
