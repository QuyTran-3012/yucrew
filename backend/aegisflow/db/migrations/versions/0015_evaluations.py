"""Kết quả đánh giá, biên nhận và lịch sử version đang dùng; chỉ thêm, không sửa."""

from alembic import op

revision = "0015_evaluations"
down_revision = "0014_bootstrap_link"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE evaluation_run (
      id TEXT CONSTRAINT pk_evaluation_run PRIMARY KEY,
      seq BIGINT GENERATED ALWAYS AS IDENTITY NOT NULL,
      case_id TEXT NOT NULL, case_version TEXT NOT NULL, case_digest TEXT NOT NULL,
      split TEXT NOT NULL, workflow TEXT,
      subject_version TEXT NOT NULL, subject JSONB NOT NULL,
      evidence_kind TEXT NOT NULL, rubric_version TEXT, scorecard JSONB,
      verdict TEXT NOT NULL, reason TEXT,
      project_id TEXT, request_id TEXT, attempt_id TEXT,
      recorded_at TIMESTAMPTZ NOT NULL, created_at TIMESTAMPTZ DEFAULT now() NOT NULL,
      CONSTRAINT uq_evaluation_run_seq UNIQUE (seq),
      CONSTRAINT fk_evaluation_run_project_id_request_id
        FOREIGN KEY (project_id, request_id) REFERENCES request(project_id, id),
      CONSTRAINT fk_evaluation_run_project_id_attempt_id
        FOREIGN KEY (project_id, attempt_id) REFERENCES attempt(project_id, id),
      CONSTRAINT ck_evaluation_run_split CHECK (split IN ('train', 'holdout')),
      CONSTRAINT ck_evaluation_run_evidence_kind
        CHECK (evidence_kind IN ('contract', 'simulated', 'live')),
      CONSTRAINT ck_evaluation_run_verdict
        CHECK (verdict IN ('blocked', 'failed', 'incomplete', 'passed')),
      CONSTRAINT ck_evaluation_run_digests CHECK
        (id ~ '^[0-9a-f]{64}$' AND case_digest ~ '^[0-9a-f]{64}$' AND subject_version ~ '^[0-9a-f]{64}$'),
      CONSTRAINT ck_evaluation_run_scorecard CHECK ((scorecard IS NULL) = (rubric_version IS NULL)),
      CONSTRAINT ck_evaluation_run_origin CHECK
        ((project_id IS NULL) = (request_id IS NULL) AND (project_id IS NULL) = (attempt_id IS NULL))
    );
    CREATE INDEX ix_evaluation_run_latest
      ON evaluation_run(case_id, case_version, evidence_kind, recorded_at, seq);
    CREATE INDEX ix_evaluation_run_subject_version ON evaluation_run(subject_version);
    CREATE INDEX ix_evaluation_run_project_id_request_id ON evaluation_run(project_id, request_id);
    CREATE INDEX ix_evaluation_run_project_id_attempt_id ON evaluation_run(project_id, attempt_id);
    CREATE TABLE evaluation_receipt (
      id TEXT CONSTRAINT pk_evaluation_receipt PRIMARY KEY,
      seq BIGINT GENERATED ALWAYS AS IDENTITY NOT NULL,
      kind TEXT NOT NULL, profile TEXT, commit_sha TEXT, payload JSONB NOT NULL,
      created_at TIMESTAMPTZ DEFAULT now() NOT NULL,
      CONSTRAINT uq_evaluation_receipt_seq UNIQUE (seq),
      CONSTRAINT ck_evaluation_receipt_kind CHECK (kind IN ('release', 'readiness', 'office')),
      CONSTRAINT ck_evaluation_receipt_id CHECK (id ~ '^[0-9a-f]{64}$'),
      CONSTRAINT ck_evaluation_receipt_target CHECK
        ((kind = 'office') = (profile IS NULL) AND (kind = 'office') = (commit_sha IS NULL))
    );
    CREATE INDEX ix_evaluation_receipt_kind_commit_sha ON evaluation_receipt(kind, commit_sha, seq);
    CREATE TABLE evaluation_version (
      scope TEXT NOT NULL, revision BIGINT NOT NULL,
      subject_version TEXT NOT NULL, subject JSONB NOT NULL,
      action TEXT NOT NULL, profile TEXT NOT NULL, reason TEXT NOT NULL,
      actor_id TEXT NOT NULL, command_key TEXT NOT NULL,
      receipt_ids TEXT[] DEFAULT '{}' NOT NULL, run_ids TEXT[] DEFAULT '{}' NOT NULL,
      created_at TIMESTAMPTZ DEFAULT now() NOT NULL,
      CONSTRAINT pk_evaluation_version PRIMARY KEY (scope, revision),
      CONSTRAINT fk_evaluation_version_actor_id FOREIGN KEY (actor_id) REFERENCES actor(id),
      CONSTRAINT uq_evaluation_version_actor_id_command_key UNIQUE (actor_id, command_key),
      CONSTRAINT ck_evaluation_version_scope CHECK (scope IN ('global')),
      CONSTRAINT ck_evaluation_version_revision CHECK (revision > 0),
      CONSTRAINT ck_evaluation_version_subject_version CHECK (subject_version ~ '^[0-9a-f]{64}$'),
      CONSTRAINT ck_evaluation_version_action CHECK (action IN ('activate', 'rollback')),
      CONSTRAINT ck_evaluation_version_reason
        CHECK (length(reason) BETWEEN 1 AND 500 AND reason ~ '[^[:space:]]')
    );
    CREATE INDEX ix_evaluation_version_actor_id ON evaluation_version(actor_id);
    CREATE FUNCTION evaluation_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      RAISE EXCEPTION 'evaluation_immutable' USING ERRCODE = '23514';
    END $$;
    CREATE TRIGGER evaluation_run_immutable BEFORE UPDATE OR DELETE ON evaluation_run
      FOR EACH ROW EXECUTE FUNCTION evaluation_append_only();
    CREATE TRIGGER evaluation_receipt_immutable BEFORE UPDATE OR DELETE ON evaluation_receipt
      FOR EACH ROW EXECUTE FUNCTION evaluation_append_only();
    CREATE TRIGGER evaluation_version_immutable BEFORE UPDATE OR DELETE ON evaluation_version
      FOR EACH ROW EXECUTE FUNCTION evaluation_append_only();
    ALTER TABLE attempt ADD COLUMN subject_version TEXT,
      ADD CONSTRAINT ck_attempt_subject_version CHECK (subject_version ~ '^[0-9a-f]{64}$');
    CREATE FUNCTION attempt_subject_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF NEW.subject_version IS DISTINCT FROM OLD.subject_version THEN
        RAISE EXCEPTION 'attempt_subject_immutable' USING ERRCODE = '23514';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER attempt_subject_immutable BEFORE UPDATE OF subject_version ON attempt
      FOR EACH ROW EXECUTE FUNCTION attempt_subject_guard();
    """)


def downgrade() -> None:
    op.execute("""
    DROP TRIGGER attempt_subject_immutable ON attempt;
    DROP FUNCTION attempt_subject_guard();
    ALTER TABLE attempt DROP COLUMN subject_version;
    DROP TABLE evaluation_version;
    DROP TABLE evaluation_receipt;
    DROP TABLE evaluation_run;
    DROP FUNCTION evaluation_append_only();
    """)
