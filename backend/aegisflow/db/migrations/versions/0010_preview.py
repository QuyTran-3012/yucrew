"""Lease preview bất biến về nguồn và chỉ tiến trạng thái."""

from alembic import op

revision = "0010_preview"
down_revision = "0009_design_thread"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
CREATE TABLE preview (
 project_id TEXT NOT NULL,
 id TEXT NOT NULL,
 request_id TEXT NOT NULL,
 install_id TEXT NOT NULL,
 target TEXT NOT NULL,
 gate_run_id TEXT NOT NULL,
 gate_revision INTEGER NOT NULL,
 request_revision INTEGER NOT NULL,
 commit_sha TEXT NOT NULL,
 artifact_id TEXT NOT NULL,
 source_digest TEXT NOT NULL,
 token_digest TEXT NOT NULL,
 mode TEXT NOT NULL,
 status TEXT NOT NULL,
 reason TEXT,
 created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
 expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
 closed_at TIMESTAMP WITH TIME ZONE,
 CONSTRAINT pk_preview PRIMARY KEY (project_id, id),
 CONSTRAINT uq_preview_id UNIQUE (id),
 CONSTRAINT fk_preview_project_id_request_id FOREIGN KEY(project_id, request_id)
  REFERENCES request (project_id, id),
 CONSTRAINT fk_preview_project_id_gate_run_id FOREIGN KEY(project_id, gate_run_id)
  REFERENCES gate (project_id, gate_run_id),
 CONSTRAINT fk_preview_project_id_request_id_artifact_id FOREIGN KEY(project_id, request_id, artifact_id)
  REFERENCES artifact (project_id, request_id, id),
 CONSTRAINT ck_preview_id CHECK (id ~ '^[a-z0-9]{16}$'),
 CONSTRAINT ck_preview_target CHECK (target IN ('design', 'candidate')),
 CONSTRAINT ck_preview_mode CHECK (mode IN ('route', 'storybook', 'static_html')),
 CONSTRAINT ck_preview_status CHECK (status IN ('requested', 'building', 'ready', 'closed', 'failed')),
 CONSTRAINT ck_preview_revisions CHECK (gate_revision >= 1 AND request_revision >= 1),
 CONSTRAINT ck_preview_commit_sha CHECK (commit_sha ~ '^[a-f0-9]{40}$'),
 CONSTRAINT ck_preview_digests CHECK (source_digest ~ '^[a-f0-9]{64}$'
  AND token_digest ~ '^[a-f0-9]{64}$'),
 CONSTRAINT ck_preview_expiry CHECK (expires_at > created_at
  AND expires_at <= created_at + interval '30 minutes'),
 CONSTRAINT ck_preview_closed_fields CHECK (
  (status IN ('closed', 'failed') AND closed_at IS NOT NULL AND reason IS NOT NULL) OR
  (status IN ('requested', 'building', 'ready') AND closed_at IS NULL AND reason IS NULL))
);
CREATE INDEX ix_preview_install_id_status ON preview (install_id, status);
CREATE INDEX ix_preview_project_id_gate_run_id ON preview (project_id, gate_run_id);
CREATE INDEX ix_preview_project_id_request_id_artifact_id ON preview (project_id, request_id, artifact_id);
CREATE UNIQUE INDEX uq_preview_open_gate ON preview (project_id, gate_run_id)
 WHERE status IN ('requested', 'building', 'ready');
    """)
    op.execute("""
    CREATE FUNCTION preview_forward_only() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION USING ERRCODE = '55000', MESSAGE = 'preview_immutable';
      END IF;
      IF (to_jsonb(OLD) - ARRAY['status','reason','closed_at']) IS DISTINCT FROM
         (to_jsonb(NEW) - ARRAY['status','reason','closed_at'])
         OR NOT ((OLD.status = 'requested' AND NEW.status IN ('building','closed','failed'))
              OR (OLD.status = 'building' AND NEW.status IN ('ready','closed','failed'))
              OR (OLD.status = 'ready' AND NEW.status IN ('closed','failed'))) THEN
        RAISE EXCEPTION USING ERRCODE = '55000', MESSAGE = 'preview_forward_only';
      END IF;
      RETURN NEW;
    END;
    $$;
    CREATE TRIGGER preview_forward_only BEFORE UPDATE OR DELETE ON preview
      FOR EACH ROW EXECUTE FUNCTION preview_forward_only();
    """)


def downgrade() -> None:
    op.execute("DROP TABLE preview; DROP FUNCTION preview_forward_only();")
