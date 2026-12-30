"""Phụ thuộc request và nguồn gốc quyết định của manager."""

from alembic import op

revision = "0012_dependencies"
down_revision = "0011_budget_policy"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE request_dependency (
      project_id TEXT NOT NULL,
      request_id TEXT NOT NULL,
      needs_request_id TEXT NOT NULL,
      condition TEXT DEFAULT 'merged' NOT NULL,
      actor_id TEXT NOT NULL,
      created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
      proven_base_sha TEXT,
      CONSTRAINT pk_request_dependency PRIMARY KEY (project_id, request_id, needs_request_id),
      CONSTRAINT fk_request_dependency_project_id_request_id
        FOREIGN KEY (project_id, request_id) REFERENCES request(project_id, id),
      CONSTRAINT fk_request_dependency_project_id_needs_request_id
        FOREIGN KEY (project_id, needs_request_id) REFERENCES request(project_id, id),
      CONSTRAINT fk_request_dependency_actor_id FOREIGN KEY (actor_id) REFERENCES actor(id),
      CONSTRAINT ck_request_dependency_not_self CHECK (request_id <> needs_request_id),
      CONSTRAINT ck_request_dependency_condition CHECK (condition = 'merged')
    );
    CREATE INDEX ix_request_dependency_project_id_needs_request_id
      ON request_dependency(project_id, needs_request_id);
    CREATE INDEX ix_request_dependency_actor_id ON request_dependency(actor_id);
    ALTER TABLE manager_decision
      ADD COLUMN stage_run_id TEXT,
      ADD COLUMN rule TEXT,
      ADD COLUMN "before" JSONB,
      ADD COLUMN "after" JSONB,
      ADD COLUMN event_key TEXT,
      ADD CONSTRAINT fk_manager_decision_project_id_stage_run_id
        FOREIGN KEY (project_id, stage_run_id) REFERENCES stage_run(project_id, id);
    CREATE INDEX ix_manager_decision_project_id_stage_run_id ON manager_decision(project_id, stage_run_id);
    CREATE UNIQUE INDEX uq_manager_decision_event
      ON manager_decision(project_id, event_key) WHERE event_key IS NOT NULL;
    """)


def downgrade() -> None:
    op.execute("""
    DROP INDEX uq_manager_decision_event;
    ALTER TABLE manager_decision
      DROP CONSTRAINT fk_manager_decision_project_id_stage_run_id,
      DROP COLUMN event_key, DROP COLUMN "after", DROP COLUMN "before",
      DROP COLUMN rule, DROP COLUMN stage_run_id;
    DROP TABLE request_dependency;
    """)
