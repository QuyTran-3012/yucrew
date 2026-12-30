"""Liên kết bất biến giữa ý định bootstrap và project."""

from alembic import op

revision = "0014_bootstrap_link"
down_revision = "0013_bootstrap"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE bootstrap_link (
      intent_id TEXT CONSTRAINT pk_bootstrap_link PRIMARY KEY,
      project_id TEXT NOT NULL, request_id TEXT,
      actor_id TEXT NOT NULL, command_key TEXT NOT NULL,
      created_at TIMESTAMPTZ DEFAULT now() NOT NULL,
      CONSTRAINT fk_bootstrap_link_intent_id FOREIGN KEY (intent_id) REFERENCES bootstrap_intent(id),
      CONSTRAINT fk_bootstrap_link_project_id FOREIGN KEY (project_id) REFERENCES project(id),
      CONSTRAINT fk_bootstrap_link_project_id_request_id
        FOREIGN KEY (project_id, request_id) REFERENCES request(project_id, id),
      CONSTRAINT fk_bootstrap_link_actor_id FOREIGN KEY (actor_id) REFERENCES actor(id),
      CONSTRAINT uq_bootstrap_link_project_id UNIQUE (project_id),
      CONSTRAINT uq_bootstrap_link_request_id UNIQUE (request_id),
      CONSTRAINT uq_bootstrap_link_actor_id_command_key UNIQUE (actor_id, command_key)
    );
    CREATE INDEX ix_bootstrap_link_project_id_request_id ON bootstrap_link(project_id, request_id);
    CREATE FUNCTION bootstrap_link_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF (to_jsonb(NEW) - 'request_id') IS DISTINCT FROM (to_jsonb(OLD) - 'request_id')
         OR (OLD.request_id IS NOT NULL AND NEW.request_id IS DISTINCT FROM OLD.request_id) THEN
        RAISE EXCEPTION 'bootstrap_link_immutable' USING ERRCODE = '23514';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER bootstrap_link_immutable BEFORE UPDATE ON bootstrap_link
      FOR EACH ROW EXECUTE FUNCTION bootstrap_link_guard();
    """)


def downgrade() -> None:
    op.execute("""
    DROP TABLE bootstrap_link;
    DROP FUNCTION bootstrap_link_guard();
    """)
