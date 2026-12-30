"""Bản nháp token GitHub chỉ worker mở được."""

from alembic import op

revision = "0025_github_token_draft"
down_revision = "0024_signin_method"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
ALTER TABLE repository_profile
 ADD COLUMN token_stored BOOLEAN NOT NULL DEFAULT false,
 ADD COLUMN token_stored_at TIMESTAMP WITH TIME ZONE,
 ADD COLUMN token_checked_at TIMESTAMP WITH TIME ZONE,
 ADD COLUMN token_result TEXT,
 ADD COLUMN revision INTEGER NOT NULL DEFAULT 1
""")
    op.execute("""
CREATE TABLE github_token_draft (
  id TEXT NOT NULL,
  project_id TEXT NOT NULL,
  profile_ref TEXT NOT NULL,
  profile_revision INTEGER,
  repository_url TEXT,
  purpose TEXT NOT NULL DEFAULT 'save',
  can_read BOOLEAN NOT NULL,
  can_push BOOLEAN NOT NULL,
  can_open_pr BOOLEAN NOT NULL,
  ciphertext BYTEA,
  key_id TEXT,
  worker_id TEXT,
  lease_expires_at TIMESTAMP WITH TIME ZONE,
  state TEXT NOT NULL DEFAULT 'pending',
  result_code TEXT,
  created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
  completed_at TIMESTAMP WITH TIME ZONE,
  expires_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now() + interval '10 minutes',
  revision INTEGER NOT NULL DEFAULT 1,
  CONSTRAINT pk_github_token_draft PRIMARY KEY (id),
  CONSTRAINT fk_github_token_draft_project_id FOREIGN KEY (project_id) REFERENCES project (id),
  CONSTRAINT ck_github_token_draft_state CHECK (
    state IN ('pending','checking','saving','saved','failed','expired','cancelled')),
  CONSTRAINT ck_github_token_draft_revision CHECK (revision >= 1),
  CONSTRAINT ck_github_token_draft_expiry CHECK (expires_at > created_at
    AND expires_at <= created_at + interval '10 minutes'),
  CONSTRAINT ck_github_token_draft_lease_pair CHECK ((worker_id IS NULL) = (lease_expires_at IS NULL)),
  CONSTRAINT ck_github_token_draft_ciphertext_pair CHECK ((ciphertext IS NULL) = (key_id IS NULL)),
  CONSTRAINT ck_github_token_draft_ciphertext_cleared CHECK (
    (state IN ('saved','failed','expired','cancelled')) = (ciphertext IS NULL))
)
""")
    op.execute(
        "CREATE INDEX ix_github_token_draft_profile ON github_token_draft "
        "(project_id, profile_ref, created_at, id)"
    )
    op.execute("CREATE INDEX ix_github_token_draft_project_id ON github_token_draft (project_id)")
    op.execute(
        "CREATE INDEX ix_github_token_draft_due ON github_token_draft (state, expires_at, lease_expires_at)"
    )

    op.execute(
        "CREATE UNIQUE INDEX uq_github_token_draft_open ON github_token_draft "
        "(project_id, profile_ref) WHERE state IN ('pending','checking','saving')"
    )


def downgrade() -> None:
    op.execute("DROP TABLE github_token_draft")
    op.execute(
        "ALTER TABLE repository_profile DROP COLUMN token_stored, DROP COLUMN token_stored_at, "
        "DROP COLUMN token_checked_at, DROP COLUMN token_result, DROP COLUMN revision"
    )
