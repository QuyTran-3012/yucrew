"""Bản kê ngữ cảnh và tham chiếu đầu ra bất biến."""

from alembic import op

revision = "0005_context"
down_revision = "0004_runtime"
branch_labels = None
depends_on = None

_UPGRADE = """
CREATE TABLE context_manifest (
 project_id TEXT NOT NULL, attempt_id TEXT NOT NULL, request_id TEXT NOT NULL,
 stage_run_id TEXT NOT NULL, stage_id TEXT NOT NULL, policy_epoch INTEGER,
 status TEXT NOT NULL, reason TEXT, base_sha TEXT NOT NULL, config_digest TEXT NOT NULL,
 manifest_digest TEXT NOT NULL, pack_sha256 TEXT NOT NULL, prompt_digest TEXT,
 estimated_tokens BIGINT NOT NULL, window_tokens BIGINT NOT NULL,
 manifest JSONB NOT NULL, parts JSONB NOT NULL, dropped JSONB NOT NULL,
 created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
 CONSTRAINT pk_context_manifest PRIMARY KEY (project_id, attempt_id),
 CONSTRAINT fk_context_manifest_project_id_stage_run_id_attempt_id
 FOREIGN KEY (project_id, stage_run_id, attempt_id) REFERENCES attempt (project_id, stage_run_id, id),
 CONSTRAINT fk_context_manifest_project_id_request_id_stage_run_id
 FOREIGN KEY (project_id, request_id, stage_run_id) REFERENCES stage_run (project_id, request_id, id),
 CONSTRAINT ck_context_manifest_status CHECK (status IN ('compiled', 'blocked')),
 CONSTRAINT ck_context_manifest_reason CHECK ((status = 'blocked') = (reason IS NOT NULL)),
 CONSTRAINT ck_context_manifest_prompt_digest CHECK ((status = 'compiled') = (prompt_digest IS NOT NULL)),
 CONSTRAINT ck_context_manifest_tokens CHECK (estimated_tokens >= 0 AND window_tokens > 0),
 CONSTRAINT ck_context_manifest_policy_epoch CHECK (policy_epoch IS NULL OR policy_epoch >= 0),
 CONSTRAINT ck_context_manifest_manifest_size CHECK (octet_length(manifest::text) <= 1048576),
 CONSTRAINT ck_context_manifest_parts_size CHECK (octet_length(parts::text) <= 1048576),
 CONSTRAINT ck_context_manifest_dropped_size CHECK (octet_length(dropped::text) <= 1048576)
);
CREATE INDEX ix_context_manifest_project_id_request_id_created_at_attempt_id
 ON context_manifest (project_id, request_id, created_at, attempt_id);
CREATE INDEX ix_context_manifest_project_id_stage_run_id_attempt_id
 ON context_manifest (project_id, stage_run_id, attempt_id);
CREATE INDEX ix_context_manifest_project_id_request_id_stage_run_id
 ON context_manifest (project_id, request_id, stage_run_id);
CREATE TABLE tool_output (
 project_id TEXT NOT NULL, attempt_id TEXT NOT NULL, sha256 TEXT NOT NULL, size_bytes BIGINT NOT NULL,
 created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
 CONSTRAINT pk_tool_output PRIMARY KEY (project_id, attempt_id, sha256),
 CONSTRAINT fk_tool_output_project_id_attempt_id
 FOREIGN KEY (project_id, attempt_id) REFERENCES attempt (project_id, id),
 CONSTRAINT ck_tool_output_sha256 CHECK (sha256 ~ '^[0-9a-f]{64}$'),
 CONSTRAINT ck_tool_output_size_bytes CHECK (size_bytes >= 0)
);
CREATE INDEX ix_tool_output_sha256 ON tool_output (sha256);
CREATE FUNCTION context_insert_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 RAISE EXCEPTION USING ERRCODE = '55000', MESSAGE = 'context_insert_only';
END;
$$;
CREATE TRIGGER context_manifest_insert_only BEFORE UPDATE OR DELETE ON context_manifest
 FOR EACH ROW EXECUTE FUNCTION context_insert_only();
CREATE TRIGGER tool_output_insert_only BEFORE UPDATE OR DELETE ON tool_output
 FOR EACH ROW EXECUTE FUNCTION context_insert_only();
"""


def _run(sql: str) -> None:
    driver = op.get_bind().connection.driver_connection
    assert driver is not None
    with driver.cursor() as cursor:
        cursor.execute(sql)


def upgrade() -> None:
    _run(_UPGRADE)


def downgrade() -> None:
    _run("DROP TABLE tool_output; DROP TABLE context_manifest; DROP FUNCTION context_insert_only();")
