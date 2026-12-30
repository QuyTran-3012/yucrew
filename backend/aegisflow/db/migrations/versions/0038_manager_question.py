"""Câu hỏi của Manager và phản hồi của chủ dự án."""

from alembic import op

revision = "0038_manager_question"
down_revision = "0037_manager_action"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE manager_question (
      project_id TEXT NOT NULL, id TEXT NOT NULL, request_id TEXT NOT NULL,
      case_id TEXT NOT NULL, task_id TEXT, revision INTEGER DEFAULT 1 NOT NULL,
      request_revision INTEGER NOT NULL, code TEXT, payload JSONB NOT NULL,
      created_at TIMESTAMPTZ DEFAULT now() NOT NULL, closed_at TIMESTAMPTZ,
      closed_reason TEXT, answered_at TIMESTAMPTZ, option_id TEXT, answer_text TEXT,
      feedback TEXT, feedback_run_id TEXT, remaining_tries INTEGER,
      CONSTRAINT pk_manager_question PRIMARY KEY (project_id, id),
      CONSTRAINT uq_manager_question_project_id_case_id UNIQUE (project_id, case_id),
      CONSTRAINT fk_manager_question_project_id_request_id FOREIGN KEY (project_id, request_id)
        REFERENCES request (project_id, id),
      CONSTRAINT fk_manager_question_project_id_case_id FOREIGN KEY (project_id, case_id)
        REFERENCES manager_case (project_id, id),
      CONSTRAINT fk_manager_question_project_id_request_id_task_id
        FOREIGN KEY (project_id, request_id, task_id)
        REFERENCES task (project_id, request_id, id),
      CONSTRAINT fk_manager_question_project_id_request_id_feedback_run_id
        FOREIGN KEY (project_id, request_id, feedback_run_id)
        REFERENCES stage_run (project_id, request_id, id),
      CONSTRAINT ck_manager_question_revision CHECK (revision > 0),
      CONSTRAINT ck_manager_question_closed CHECK ((closed_at IS NULL) = (closed_reason IS NULL)),
      CONSTRAINT ck_manager_question_answer CHECK (answered_at IS NULL OR (closed_at IS NOT NULL
        AND feedback IS NOT NULL AND ((option_id IS NULL) != (answer_text IS NULL)))),
      CONSTRAINT ck_manager_question_tries CHECK (remaining_tries BETWEEN 1 AND 5)
    );
    CREATE UNIQUE INDEX uq_manager_question_open ON manager_question (project_id, request_id)
      WHERE closed_at IS NULL;
    CREATE INDEX ix_manager_question_project_id_request_id_task_id
      ON manager_question (project_id, request_id, task_id);
    CREATE INDEX ix_manager_question_project_id_request_id_feedback_run_id
      ON manager_question (project_id, request_id, feedback_run_id)
    """)


def downgrade() -> None:
    op.execute("""
      UPDATE request r SET blocked_reason=c.blocked_reason, revision=r.revision+1
      FROM manager_question q JOIN manager_case c ON c.project_id=q.project_id AND c.id=q.case_id
      WHERE r.project_id=q.project_id AND r.id=q.request_id AND r.blocked_reason='manager_question'
    """)
    op.drop_table("manager_question")
