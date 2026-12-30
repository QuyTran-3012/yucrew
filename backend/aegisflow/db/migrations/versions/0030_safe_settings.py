"""Cài đặt an toàn do chủ sở hữu chọn."""

from alembic import op

revision = "0030_safe_settings"
down_revision = "0029_model_allowance"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE safe_setting (
      key TEXT CONSTRAINT pk_safe_setting PRIMARY KEY,
      value JSONB NOT NULL,
      revision BIGINT NOT NULL CONSTRAINT ck_safe_setting_revision CHECK (revision > 0),
      changed_by TEXT NOT NULL,
      changed_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
      CONSTRAINT ck_safe_setting_key CHECK
        (key IN ('timezone', 'language', 'dependencies', 'knowledge', 'previews'))
    )
    """)


def downgrade() -> None:
    op.drop_table("safe_setting")
