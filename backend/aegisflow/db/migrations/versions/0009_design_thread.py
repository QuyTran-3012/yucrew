"""Lưu góp ý theo đối tượng của thiết kế."""

from alembic import op

revision = "0009_design_thread"
down_revision = "0008_ui_baseline"
branch_labels = None
depends_on = None

_UPGRADE = """
CREATE TABLE design_thread (
 project_id TEXT NOT NULL, id TEXT NOT NULL, request_id TEXT NOT NULL,
 target_kind TEXT NOT NULL, target_id TEXT NOT NULL, opened_digest TEXT NOT NULL,
 body TEXT NOT NULL, created_by TEXT NOT NULL,
 created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
 status TEXT NOT NULL, closed_by TEXT, closed_at TIMESTAMP WITH TIME ZONE,
 close_reason TEXT, revision INTEGER DEFAULT 1 NOT NULL,
 CONSTRAINT pk_design_thread PRIMARY KEY (project_id, id),
 CONSTRAINT fk_design_thread_project_id_request_id FOREIGN KEY (project_id, request_id)
  REFERENCES request (project_id, id),
 CONSTRAINT fk_design_thread_created_by FOREIGN KEY (created_by) REFERENCES actor (id),
 CONSTRAINT fk_design_thread_closed_by FOREIGN KEY (closed_by) REFERENCES actor (id),
 CONSTRAINT ck_design_thread_target_kind CHECK (target_kind IN ('component', 'token', 'screen', 'node')),
 CONSTRAINT ck_design_thread_status CHECK (status IN ('open', 'closed')),
 CONSTRAINT ck_design_thread_target_id CHECK (length(target_id) BETWEEN 1 AND 2000),
 CONSTRAINT ck_design_thread_body CHECK (length(body) BETWEEN 1 AND 4000),
 CONSTRAINT ck_design_thread_revision CHECK (revision >= 1),
 CONSTRAINT ck_design_thread_closed_fields CHECK (
  (status = 'closed') = (closed_by IS NOT NULL AND closed_at IS NOT NULL AND close_reason IS NOT NULL)
 )
);
CREATE INDEX ix_design_thread_project_id_request_id_status
 ON design_thread (project_id, request_id, status);
CREATE INDEX ix_design_thread_created_by ON design_thread (created_by);
CREATE INDEX ix_design_thread_closed_by ON design_thread (closed_by);
CREATE FUNCTION design_thread_close_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF OLD.status <> 'open' OR NEW.status <> 'closed' OR NEW.revision <> OLD.revision + 1
    OR NEW.project_id IS DISTINCT FROM OLD.project_id
    OR NEW.id IS DISTINCT FROM OLD.id
    OR NEW.request_id IS DISTINCT FROM OLD.request_id
    OR NEW.target_kind IS DISTINCT FROM OLD.target_kind
    OR NEW.target_id IS DISTINCT FROM OLD.target_id
    OR NEW.opened_digest IS DISTINCT FROM OLD.opened_digest
    OR NEW.body IS DISTINCT FROM OLD.body
    OR NEW.created_by IS DISTINCT FROM OLD.created_by
    OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
  RAISE EXCEPTION USING ERRCODE = '55000', MESSAGE = 'design_thread_close_only';
 END IF;
 RETURN NEW;
END;
$$;
CREATE TRIGGER design_thread_close_only BEFORE UPDATE OR DELETE ON design_thread
 FOR EACH ROW EXECUTE FUNCTION design_thread_close_only();
"""


def _run(sql: str) -> None:
    driver = op.get_bind().connection.driver_connection
    assert driver is not None
    with driver.cursor() as cursor:
        cursor.execute(sql)


def upgrade() -> None:
    _run(_UPGRADE)


def downgrade() -> None:
    _run("DROP TABLE design_thread; DROP FUNCTION design_thread_close_only();")
