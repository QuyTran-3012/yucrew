"""Bảng kiểm soát runtime."""

from alembic import op

revision = "0004_runtime"
down_revision = "0003_budget"
branch_labels = None
depends_on = None

_UPGRADE = """
CREATE TABLE runtime_profile (
 id TEXT NOT NULL, cli TEXT NOT NULL, cli_version TEXT NOT NULL, os TEXT NOT NULL,
 backend TEXT NOT NULL, binary_sha256 TEXT NOT NULL, status TEXT DEFAULT 'blocked' NOT NULL,
 report JSONB, report_digest TEXT, certified_at TIMESTAMP WITH TIME ZONE,
 enabled_at TIMESTAMP WITH TIME ZONE, revision INTEGER DEFAULT 1 NOT NULL,
 CONSTRAINT pk_runtime_profile PRIMARY KEY (id),
 CONSTRAINT ck_runtime_profile_status CHECK (status IN ('blocked', 'certified', 'enabled', 'disabled')),
 CONSTRAINT ck_runtime_profile_certification CHECK (status NOT IN ('certified', 'enabled') OR
   (report IS NOT NULL AND report_digest IS NOT NULL AND certified_at IS NOT NULL))
);
CREATE TABLE runtime_probe (
 profile_id TEXT NOT NULL, path_found BOOLEAN NOT NULL, sha256 TEXT, version TEXT,
 reason TEXT, checked_at TIMESTAMP WITH TIME ZONE NOT NULL,
 CONSTRAINT pk_runtime_probe PRIMARY KEY (profile_id)
);
CREATE TABLE runtime_account (
 id TEXT NOT NULL, provider TEXT NOT NULL, label TEXT NOT NULL, status TEXT NOT NULL,
 epoch INTEGER DEFAULT 1 NOT NULL, created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
 revoked_at TIMESTAMP WITH TIME ZONE,
 CONSTRAINT pk_runtime_account PRIMARY KEY (id),
 CONSTRAINT ck_runtime_account_status CHECK (status IN ('active', 'revoked')),
 CONSTRAINT ck_runtime_account_revoked_at CHECK (status <> 'revoked' OR revoked_at IS NOT NULL)
);
CREATE TABLE runtime_attempt (
 project_id TEXT NOT NULL, attempt_id TEXT NOT NULL, profile_id TEXT NOT NULL, account_id TEXT,
 account_epoch INTEGER, container_name TEXT NOT NULL, container_id TEXT,
 container_started_at TIMESTAMP WITH TIME ZONE, ack_seq INTEGER DEFAULT 0 NOT NULL,
 exit_code INTEGER, extinction TEXT, created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
 closed_at TIMESTAMP WITH TIME ZONE,
 CONSTRAINT pk_runtime_attempt PRIMARY KEY (project_id, attempt_id),
 CONSTRAINT fk_runtime_attempt_project_id_attempt_id
 FOREIGN KEY (project_id, attempt_id) REFERENCES attempt (project_id, id),
 CONSTRAINT fk_runtime_attempt_profile_id FOREIGN KEY (profile_id) REFERENCES runtime_profile (id),
 CONSTRAINT fk_runtime_attempt_account_id FOREIGN KEY (account_id) REFERENCES runtime_account (id),
 CONSTRAINT uq_runtime_attempt_container_name UNIQUE (container_name),
 CONSTRAINT ck_runtime_attempt_extinction CHECK (extinction IN ('confirmed', 'survivors', 'unknown')),
 CONSTRAINT ck_runtime_attempt_closed_at CHECK
 (closed_at IS NULL OR (extinction IS NOT NULL AND extinction = 'confirmed'))
);
CREATE INDEX ix_runtime_attempt_profile_id ON runtime_attempt (profile_id);
CREATE INDEX ix_runtime_attempt_account_id ON runtime_attempt (account_id);
CREATE INDEX ix_runtime_attempt_open ON runtime_attempt (created_at) WHERE closed_at IS NULL;
"""


def _run(sql: str) -> None:
    driver = op.get_bind().connection.driver_connection
    assert driver is not None
    with driver.cursor() as cursor:
        cursor.execute(sql)


def upgrade() -> None:
    _run(_UPGRADE)


def downgrade() -> None:
    _run(
        "DROP TABLE runtime_attempt; DROP TABLE runtime_probe; "
        "DROP TABLE runtime_account; DROP TABLE runtime_profile;"
    )
