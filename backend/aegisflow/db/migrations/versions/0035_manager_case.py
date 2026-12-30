"""Hồ sơ sửa lỗi của Manager và công tắc an toàn."""

from alembic import op

revision = "0035_manager_case"
down_revision = "0034_system_ops"
branch_labels = None
depends_on = None


def _keys(values: str) -> None:
    op.execute("ALTER TABLE safe_setting DROP CONSTRAINT ck_safe_setting_key")
    op.execute(f"ALTER TABLE safe_setting ADD CONSTRAINT ck_safe_setting_key CHECK (key IN ({values}))")


def upgrade() -> None:
    op.execute("ALTER TABLE manager_decision DROP CONSTRAINT ck_manager_decision_source")
    op.execute(
        "ALTER TABLE manager_decision ADD CONSTRAINT ck_manager_decision_source "
        "CHECK (source IN ('policy', 'llm'))"
    )
    _keys("'timezone', 'language', 'dependencies', 'knowledge', 'previews', 'manager_fix'")
    op.execute("""
    CREATE TABLE manager_case (
    project_id TEXT NOT NULL,
    id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    stage_run_id TEXT NOT NULL,
    attempt_id TEXT NOT NULL,
    task_id TEXT,
    stage_id TEXT NOT NULL,
    error_kind TEXT NOT NULL,
    blocked_reason TEXT NOT NULL,
    original_status TEXT NOT NULL,
    signature TEXT NOT NULL,
    code_digest TEXT,
    state TEXT DEFAULT 'queued' NOT NULL,
    revision INTEGER DEFAULT 1 NOT NULL,
    claim_owner TEXT,
    claim_expires_at TIMESTAMP WITH TIME ZONE,
    ticket JSONB,
    action TEXT,
    stop_reason TEXT,
    call_attempt_id TEXT,
    usage_id TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    ended_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT pk_manager_case PRIMARY KEY (project_id, id),
    CONSTRAINT uq_manager_case_project_id_attempt_id UNIQUE (project_id, attempt_id),
    CONSTRAINT fk_manager_case_project_id_request_id FOREIGN KEY(project_id, request_id) REFERENCES
      request (project_id, id),
    CONSTRAINT fk_manager_case_project_id_request_id_stage_run_id FOREIGN KEY(project_id,
      request_id, stage_run_id) REFERENCES stage_run (project_id, request_id, id),
    CONSTRAINT fk_manager_case_project_id_stage_run_id_attempt_id FOREIGN KEY(project_id,
      stage_run_id, attempt_id) REFERENCES attempt (project_id, stage_run_id, id),
    CONSTRAINT fk_manager_case_project_id_request_id_task_id FOREIGN KEY(project_id, request_id,
      task_id) REFERENCES task (project_id, request_id, id),
    CONSTRAINT fk_manager_case_project_id_request_id_call_attempt_id FOREIGN KEY(project_id,
      request_id, call_attempt_id) REFERENCES attempt (project_id, request_id, id),
    CONSTRAINT fk_manager_case_project_id_usage_id FOREIGN KEY(project_id, usage_id) REFERENCES
      usage_record (project_id, id),
    CONSTRAINT ck_manager_case_error_kind CHECK (error_kind IN ('quota', 'auth', 'timeout', 'crash',
      'test_fail', 'budget', 'artifact_invalid', 'sandbox_violation', 'scope_violation',
      'review_changes', 'design_check_fail', 'qa_fail', 'design_drift', 'preview_unavailable',
      'environment_missing', 'security_blocked', 'stale_revision', 'reconciliation_required',
      'no_change')),
    CONSTRAINT ck_manager_case_state CHECK (state IN ('queued', 'asking', 'decided', 'stopped')),
    CONSTRAINT ck_manager_case_original_status CHECK (original_status IN ('blocked', 'failed')),
    CONSTRAINT ck_manager_case_revision CHECK (revision > 0),
    CONSTRAINT ck_manager_case_signature CHECK (signature ~ '^[0-9a-f]{64}$'),
    CONSTRAINT ck_manager_case_code_digest CHECK (code_digest ~ '^[0-9a-f]{64}$'),
    CONSTRAINT ck_manager_case_claim CHECK ((claim_owner IS NULL) = (claim_expires_at IS NULL)),
    CONSTRAINT ck_manager_case_ended CHECK ((state IN ('decided', 'stopped')) = (ended_at IS NOT
      NULL)),
    CONSTRAINT ck_manager_case_decision CHECK (state != 'decided' OR (action IS NOT NULL AND ticket
      IS NOT NULL)),
    CONSTRAINT ck_manager_case_stop CHECK ((state = 'stopped') = (stop_reason IS NOT NULL))
    );
    CREATE INDEX ix_manager_case_project_id_request_id_call_attempt_id ON manager_case (project_id,
      request_id, call_attempt_id);
    CREATE INDEX ix_manager_case_project_id_request_id_stage_run_id ON manager_case (project_id,
      request_id, stage_run_id);
    CREATE INDEX ix_manager_case_project_id_request_id_task_id ON manager_case (project_id,
      request_id, task_id);
    CREATE INDEX ix_manager_case_project_id_stage_run_id_attempt_id ON manager_case (project_id,
      stage_run_id, attempt_id);
    CREATE INDEX ix_manager_case_project_id_usage_id ON manager_case (project_id, usage_id);
    CREATE INDEX ix_manager_case_state_created_at_project_id_id ON manager_case (state, created_at,
      project_id, id)
    """)

    op.execute("""
    CREATE TABLE manager_call (
      project_id TEXT NOT NULL, id TEXT NOT NULL, case_id TEXT NOT NULL,
      account_id TEXT NOT NULL, model TEXT NOT NULL, state TEXT DEFAULT 'prepared' NOT NULL,
      usage_id TEXT, created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
      CONSTRAINT pk_manager_call PRIMARY KEY (project_id, id),
      CONSTRAINT fk_manager_call_project_id_case_id FOREIGN KEY (project_id, case_id)
        REFERENCES manager_case (project_id, id),
      CONSTRAINT fk_manager_call_project_id_id FOREIGN KEY (project_id, id)
        REFERENCES reservation (project_id, id),
      CONSTRAINT fk_manager_call_project_id_usage_id FOREIGN KEY (project_id, usage_id)
        REFERENCES usage_record (project_id, id),
      CONSTRAINT ck_manager_call_state CHECK
        (state IN ('prepared', 'sent', 'answered', 'unknown', 'not_sent', 'refused'))
    );
    CREATE INDEX ix_manager_call_project_id_case_id ON manager_call (project_id, case_id);
    CREATE INDEX ix_manager_call_project_id_usage_id ON manager_call (project_id, usage_id)
    """)


def downgrade() -> None:
    op.execute("UPDATE manager_decision SET source = 'policy' WHERE source = 'llm'")
    op.execute("ALTER TABLE manager_decision DROP CONSTRAINT ck_manager_decision_source")
    op.execute(
        "ALTER TABLE manager_decision ADD CONSTRAINT ck_manager_decision_source CHECK (source IN ('policy'))"
    )
    op.execute("""
    UPDATE request r SET
      status = CASE WHEN r.status = 'paused' THEN r.status ELSE c.original_status END,
      previous_status = CASE WHEN r.status = 'paused' THEN c.original_status ELSE r.previous_status END,
      blocked_reason = c.blocked_reason, revision = r.revision + 1, updated_at = now()
    FROM (
      SELECT DISTINCT ON (project_id, request_id)
        project_id, request_id, original_status, blocked_reason
      FROM manager_case ORDER BY project_id, request_id, created_at DESC, id DESC
    ) c
    WHERE r.project_id = c.project_id AND r.id = c.request_id
      AND r.blocked_reason = 'manager_fixing' AND r.status IN ('blocked', 'paused')
    """)
    op.drop_table("manager_call")
    op.drop_table("manager_case")
    op.execute("DELETE FROM safe_setting WHERE key = 'manager_fix'")
    _keys("'timezone', 'language', 'dependencies', 'knowledge', 'previews'")
