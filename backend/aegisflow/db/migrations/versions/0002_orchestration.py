"""Bổ sung schema điều phối và hàng đợi."""

from pathlib import Path

from alembic import op
from sqlalchemy import text

revision = "0002_orchestration"
down_revision = "0001_core"
branch_labels = None
depends_on = None


_UPGRADE = """
ALTER TABLE task
    DROP CONSTRAINT uq_task_project_id_key,
    ADD CONSTRAINT uq_task_project_id_request_id_key UNIQUE (project_id, request_id, key);

ALTER TABLE request ADD COLUMN blocked_reason text;

ALTER TABLE request ADD COLUMN policy_epoch integer NOT NULL DEFAULT 0;

ALTER TABLE request ADD COLUMN extra_attempts integer NOT NULL DEFAULT 0;

ALTER TABLE request
    ADD CONSTRAINT ck_request_orchestration_counts
    CHECK (policy_epoch >= 0 AND extra_attempts >= 0);

ALTER TABLE stage_run ADD COLUMN step_index integer;

ALTER TABLE stage_run ADD COLUMN run_no integer NOT NULL DEFAULT 1;

ALTER TABLE stage_run ADD COLUMN plan_version integer;

ALTER TABLE stage_run ADD COLUMN reason text;

UPDATE stage_run SET reason = 'legacy' WHERE status = 'skipped';

ALTER TABLE stage_run ADD COLUMN queued_at timestamptz NOT NULL DEFAULT now();

ALTER TABLE stage_run ADD COLUMN not_before timestamptz;

ALTER TABLE stage_run
    ADD CONSTRAINT ck_stage_run_skipped_reason
    CHECK (status <> 'skipped' OR reason IS NOT NULL);

CREATE UNIQUE INDEX uq_stage_run_step ON stage_run (project_id, request_id, step_index, run_no)
    WHERE step_index IS NOT NULL;

ALTER TABLE attempt ADD COLUMN request_id text;

UPDATE attempt a SET request_id = s.request_id
    FROM stage_run s
    WHERE s.project_id = a.project_id AND s.id = a.stage_run_id;

ALTER TABLE attempt ALTER COLUMN request_id SET NOT NULL;

ALTER TABLE attempt ADD COLUMN worker_id text;

ALTER TABLE attempt ADD COLUMN heartbeat_at timestamptz;

ALTER TABLE attempt ADD COLUMN holds_write boolean NOT NULL DEFAULT false;

ALTER TABLE attempt DROP CONSTRAINT fk_attempt_project_id_stage_run_id;

ALTER TABLE attempt
    ADD CONSTRAINT fk_attempt_project_id_request_id_stage_run_id
    FOREIGN KEY (project_id, request_id, stage_run_id)
    REFERENCES stage_run (project_id, request_id, id);

CREATE INDEX ix_attempt_project_id_request_id_stage_run_id ON attempt (project_id, request_id, stage_run_id);

ALTER TABLE attempt
    ADD CONSTRAINT uq_attempt_project_id_stage_run_id_generation
    UNIQUE (project_id, stage_run_id, generation);

ALTER TABLE attempt
    ADD CONSTRAINT ck_attempt_writer_lease
    CHECK (NOT holds_write OR (lease_expires_at IS NOT NULL AND ended_at IS NULL));

CREATE UNIQUE INDEX uq_attempt_writer ON attempt (project_id, request_id) WHERE holds_write;

ALTER TABLE artifact
    ADD CONSTRAINT uq_artifact_project_id_request_id_id
    UNIQUE (project_id, request_id, id);

ALTER TABLE plan DROP CONSTRAINT fk_plan_project_id_artifact_id;

DROP INDEX ix_plan_project_id_artifact_id;

ALTER TABLE plan
    ADD CONSTRAINT fk_plan_project_id_request_id_artifact_id
    FOREIGN KEY (project_id, request_id, artifact_id)
    REFERENCES artifact (project_id, request_id, id);

CREATE INDEX ix_plan_project_id_request_id_artifact_id ON plan (project_id, request_id, artifact_id);

CREATE TABLE retry_grant (
    project_id TEXT NOT NULL,
    id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    task_id TEXT,
    stage_run_id TEXT,
    logical_job TEXT NOT NULL,
    cause TEXT NOT NULL,
    ordinal INTEGER NOT NULL,
    at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_retry_grant PRIMARY KEY (project_id, id),
    CONSTRAINT uq_retry_grant_project_id_request_id_logical_job_cause_ordinal
        UNIQUE (project_id, request_id, logical_job, cause, ordinal),
    CONSTRAINT fk_retry_grant_project_id_request_id FOREIGN KEY(project_id, request_id)
        REFERENCES request (project_id, id),
    CONSTRAINT fk_retry_grant_project_id_request_id_task_id FOREIGN KEY(project_id, request_id, task_id)
        REFERENCES task (project_id, request_id, id),
    CONSTRAINT fk_retry_grant_project_id_request_id_stage_run_id
        FOREIGN KEY(project_id, request_id, stage_run_id)
        REFERENCES stage_run (project_id, request_id, id)
);

CREATE INDEX ix_retry_grant_project_id_request_id_task_id ON retry_grant (project_id, request_id, task_id);

CREATE INDEX ix_retry_grant_project_id_request_id_stage_run_id
    ON retry_grant (project_id, request_id, stage_run_id);

CREATE TABLE recovery_step (
    project_id TEXT NOT NULL,
    attempt_id TEXT NOT NULL,
    step TEXT NOT NULL,
    result JSONB NOT NULL,
    at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_recovery_step PRIMARY KEY (project_id, attempt_id, step),
    CONSTRAINT fk_recovery_step_project_id_attempt_id FOREIGN KEY(project_id, attempt_id)
        REFERENCES attempt (project_id, id)
);

CREATE TABLE external_operation (
    project_id TEXT NOT NULL,
    id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    base_sha TEXT,
    head_sha TEXT,
    status TEXT NOT NULL,
    receipt JSONB,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    settled_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT pk_external_operation PRIMARY KEY (project_id, id),
    CONSTRAINT fk_external_operation_project_id_request_id FOREIGN KEY(project_id, request_id)
        REFERENCES request (project_id, id),
    CONSTRAINT uq_external_operation_project_id_request_id_kind_base_s_56c7
        UNIQUE NULLS NOT DISTINCT (project_id, request_id, kind, base_sha, head_sha),
    CONSTRAINT ck_external_operation_status CHECK (status IN ('intended', 'confirmed', 'failed', 'unknown'))
);

CREATE TABLE worker_heartbeat (
    worker_id TEXT NOT NULL,
    started_at TIMESTAMP WITH TIME ZONE NOT NULL,
    seen_at TIMESTAMP WITH TIME ZONE NOT NULL,
    stopped_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT pk_worker_heartbeat PRIMARY KEY (worker_id)
);

CREATE TABLE incident (
    id TEXT NOT NULL,
    kind TEXT NOT NULL,
    subject TEXT NOT NULL,
    opened_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    closed_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT pk_incident PRIMARY KEY (id)
);

CREATE UNIQUE INDEX uq_incident_open ON incident (kind, subject) WHERE closed_at IS NULL;
"""

_DOWNGRADE = """
ALTER TABLE task
    DROP CONSTRAINT uq_task_project_id_request_id_key,
    ADD CONSTRAINT uq_task_project_id_key UNIQUE (project_id, key);

DROP TABLE recovery_step, retry_grant, external_operation, worker_heartbeat, incident;

DROP INDEX ix_plan_project_id_request_id_artifact_id;

ALTER TABLE plan DROP CONSTRAINT fk_plan_project_id_request_id_artifact_id;

ALTER TABLE plan
    ADD CONSTRAINT fk_plan_project_id_artifact_id
    FOREIGN KEY (project_id, artifact_id)
    REFERENCES artifact (project_id, id);

CREATE INDEX ix_plan_project_id_artifact_id ON plan (project_id, artifact_id);

ALTER TABLE artifact DROP CONSTRAINT uq_artifact_project_id_request_id_id;

DROP INDEX uq_attempt_writer;

DROP INDEX ix_attempt_project_id_request_id_stage_run_id;

ALTER TABLE attempt
    DROP CONSTRAINT fk_attempt_project_id_request_id_stage_run_id,
    DROP CONSTRAINT uq_attempt_project_id_stage_run_id_generation,
    DROP CONSTRAINT ck_attempt_writer_lease;

ALTER TABLE attempt
    ADD CONSTRAINT fk_attempt_project_id_stage_run_id
    FOREIGN KEY (project_id, stage_run_id)
    REFERENCES stage_run (project_id, id);

ALTER TABLE attempt
    DROP COLUMN request_id,
    DROP COLUMN worker_id,
    DROP COLUMN heartbeat_at,
    DROP COLUMN holds_write;

DROP INDEX uq_stage_run_step;

ALTER TABLE stage_run
    DROP CONSTRAINT ck_stage_run_skipped_reason,
    DROP COLUMN step_index,
    DROP COLUMN run_no,
    DROP COLUMN plan_version,
    DROP COLUMN reason,
    DROP COLUMN queued_at,
    DROP COLUMN not_before;

ALTER TABLE request
    DROP CONSTRAINT ck_request_orchestration_counts,
    DROP COLUMN blocked_reason,
    DROP COLUMN policy_epoch,
    DROP COLUMN extra_attempts;
"""

# Chỉ xóa đối tượng Procrastinate thuộc schema hiện tại.
_DROP_PROCRASTINATE = r"""
DO $$ DECLARE r record; BEGIN
        FOR r IN SELECT p.oid::regprocedure AS signature FROM pg_proc p
            JOIN pg_namespace n ON n.oid = p.pronamespace
            WHERE n.nspname = current_schema() AND p.proname LIKE 'procrastinate\_%' ESCAPE '\'
        LOOP EXECUTE 'DROP FUNCTION IF EXISTS ' || r.signature || ' CASCADE'; END LOOP;
        FOR r IN SELECT quote_ident(tablename) AS name FROM pg_tables
            WHERE schemaname = current_schema() AND tablename LIKE 'procrastinate\_%' ESCAPE '\'
        LOOP EXECUTE 'DROP TABLE IF EXISTS ' || r.name || ' CASCADE'; END LOOP;
        FOR r IN SELECT quote_ident(t.typname) AS name FROM pg_type t
            JOIN pg_namespace n ON n.oid = t.typnamespace
            WHERE n.nspname = current_schema()
              AND t.typname LIKE 'procrastinate\_%' ESCAPE '\'
              AND t.typtype IN ('e', 'c')
        LOOP EXECUTE 'DROP TYPE IF EXISTS ' || r.name || ' CASCADE'; END LOOP;
    END $$
"""


def _run(sql: str) -> None:
    """Chạy nhiều câu lệnh trong giao dịch của người gọi, không diễn giải dấu %."""
    driver = op.get_bind().connection.driver_connection
    assert driver is not None
    with driver.cursor() as cursor:
        cursor.execute(sql)


def upgrade() -> None:
    _run((Path(__file__).parent.parent / "procrastinate_3_12_0.sql").read_text())
    bad = op.get_bind().scalar(
        text("""SELECT count(*) FROM plan p JOIN artifact a
        ON a.project_id = p.project_id AND a.id = p.artifact_id
        WHERE a.request_id <> p.request_id""")
    )
    if bad:
        raise RuntimeError(f"Plan references artifacts of other requests: {bad}")
    _run(_UPGRADE)


def downgrade() -> None:
    _run(_DOWNGRADE)
    _run(_DROP_PROCRASTINATE)
