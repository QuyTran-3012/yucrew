"""Lưu chính sách đăng nhập và nguồn xác thực của phiên."""

from alembic import op

revision = "0042_password_login"
down_revision = "0041_skill_community"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE session ADD COLUMN passwordless BOOLEAN NOT NULL DEFAULT false")
    op.execute("ALTER TABLE safe_setting DROP CONSTRAINT ck_safe_setting_key")
    op.execute(
        "ALTER TABLE safe_setting ADD CONSTRAINT ck_safe_setting_key CHECK "
        "(key IN ('timezone', 'language', 'dependencies', 'knowledge', 'previews', "
        "'manager_fix', 'password_login'))"
    )


def downgrade() -> None:
    op.execute("UPDATE session SET revoked_at = now() WHERE passwordless AND revoked_at IS NULL")
    op.execute("DELETE FROM safe_setting WHERE key = 'password_login'")
    op.execute("ALTER TABLE safe_setting DROP CONSTRAINT ck_safe_setting_key")
    op.execute(
        "ALTER TABLE safe_setting ADD CONSTRAINT ck_safe_setting_key CHECK "
        "(key IN ('timezone', 'language', 'dependencies', 'knowledge', 'previews', 'manager_fix'))"
    )
    op.drop_column("session", "passwordless")
