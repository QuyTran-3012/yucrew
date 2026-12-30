"""Kết quả quét stack theo phiên bản repository."""

from alembic import op

revision = "0021_library_scan"
down_revision = "0020_stack_library"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
CREATE TABLE project_library_scan (
  project_id TEXT NOT NULL,
  repository_id TEXT NOT NULL,
  repository_epoch INTEGER NOT NULL,
  base_sha TEXT NOT NULL,
  library_digest TEXT NOT NULL,
  proposal JSONB,
  scanned_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
  error_code TEXT,
  retry_at TIMESTAMP WITH TIME ZONE,
  CONSTRAINT pk_project_library_scan PRIMARY KEY (project_id),
  CONSTRAINT fk_project_library_scan_project_id FOREIGN KEY (project_id) REFERENCES project (id),
  CONSTRAINT ck_project_library_scan_proposal CHECK (jsonb_typeof(proposal) = 'object'),
  CONSTRAINT ck_project_library_scan_proposal_size CHECK (octet_length(proposal::text) <= 262144),
  CONSTRAINT ck_project_library_scan_result CHECK (
    (proposal IS NOT NULL AND error_code IS NULL AND retry_at IS NULL) OR
    (proposal IS NULL AND error_code IS NOT NULL AND retry_at IS NOT NULL))
)
""")


def downgrade() -> None:
    op.execute("DROP TABLE project_library_scan")
