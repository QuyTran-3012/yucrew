"""Lưu báo cáo hệ thống và hàng đợi ops."""

from alembic import op

revision = "0034_system_ops"
down_revision = "0033_no_change"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE system_status (
      singleton boolean DEFAULT true NOT NULL, report jsonb NOT NULL,
      checked_at timestamptz NOT NULL, revision bigint NOT NULL,
      CONSTRAINT pk_system_status PRIMARY KEY (singleton),
      CONSTRAINT ck_system_status_singleton CHECK (singleton),
      CONSTRAINT ck_system_status_revision CHECK (revision > 0)
    );
    CREATE TABLE system_command (
      id text NOT NULL, action text NOT NULL, service text, mode text, input jsonb NOT NULL,
      idempotency_key text NOT NULL, asked_by text NOT NULL, asked_at timestamptz NOT NULL,
      started_at timestamptz, ended_at timestamptz, wait_ended_at timestamptz,
      state text NOT NULL, code text, output jsonb, revision bigint NOT NULL,
      CONSTRAINT pk_system_command PRIMARY KEY (id),
      CONSTRAINT uq_system_command_idempotency_key UNIQUE (idempotency_key),
      CONSTRAINT ck_system_command_action CHECK (action IN
        ('check','restart','stop','start','logs','cleanup_list','cleanup')),
      CONSTRAINT ck_system_command_service CHECK (service IN
        ('database','api','web','proxy','worker','timer','preview')),
      CONSTRAINT ck_system_command_mode CHECK (mode IN ('wait','now')),
      CONSTRAINT ck_system_command_state CHECK (state IN ('waiting','running','done','failed','expired')),
      CONSTRAINT ck_system_command_revision CHECK (revision > 0)
    );
    CREATE UNIQUE INDEX ix_system_command_open_service ON system_command (service)
      WHERE action IN ('restart','stop','start') AND state IN ('waiting','running');
    """)


def downgrade() -> None:
    op.execute("DROP TABLE system_command; DROP TABLE system_status")
