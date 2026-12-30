"""Chính sách trần ngày chỉ thêm dòng."""

from alembic import op

revision = "0011_budget_policy"
down_revision = "0010_preview"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE budget_policy (
      id BIGINT GENERATED ALWAYS AS IDENTITY CONSTRAINT pk_budget_policy PRIMARY KEY,
      project_id TEXT CONSTRAINT fk_budget_policy_project_id REFERENCES project(id),
      revision BIGINT NOT NULL CONSTRAINT ck_budget_policy_revision CHECK (revision > 0),
      day_tokens BIGINT NOT NULL CONSTRAINT ck_budget_policy_day_tokens CHECK (day_tokens > 0),
      alert_percent INTEGER NOT NULL CONSTRAINT ck_budget_policy_alert_percent
        CHECK (alert_percent BETWEEN 1 AND 100),
      actor_id TEXT NOT NULL CONSTRAINT fk_budget_policy_actor_id REFERENCES actor(id),
      reason TEXT NOT NULL CONSTRAINT ck_budget_policy_reason
        CHECK (length(reason) BETWEEN 1 AND 500 AND reason ~ '[^[:space:]]'),
      command_key TEXT,
      created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
      CONSTRAINT uq_budget_policy_project_id_revision UNIQUE NULLS NOT DISTINCT (project_id, revision)
    );
    CREATE INDEX ix_budget_policy_actor_id ON budget_policy (actor_id);
    CREATE UNIQUE INDEX uq_budget_policy_global_command
      ON budget_policy (actor_id, command_key) WHERE project_id IS NULL AND command_key IS NOT NULL;
    CREATE TRIGGER budget_policy_insert_only BEFORE UPDATE OR DELETE ON budget_policy
      FOR EACH ROW EXECUTE FUNCTION context_insert_only();
    """)


def downgrade() -> None:
    op.drop_table("budget_policy")
