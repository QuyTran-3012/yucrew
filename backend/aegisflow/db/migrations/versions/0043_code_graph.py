"""Lưu trạng thái bản đồ mã theo commit."""

from alembic import op

revision = "0043_code_graph"
down_revision = "0042_password_login"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE repository_binding DROP COLUMN graphify_stale")
    op.execute("ALTER TABLE repository_binding ADD COLUMN code_map BOOLEAN NOT NULL DEFAULT true")
    op.execute("""
        CREATE TABLE code_graph (
            project_id TEXT NOT NULL, repository_id TEXT NOT NULL, commit_sha TEXT NOT NULL,
            reason TEXT NOT NULL, state TEXT NOT NULL, error_code TEXT, tree_sha TEXT,
            attempts INTEGER NOT NULL DEFAULT 0, lease_owner TEXT, lease_expires_at TIMESTAMPTZ,
            fence INTEGER NOT NULL DEFAULT 0, retry_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            ready_at TIMESTAMPTZ, default_seen_at TIMESTAMPTZ, code_files INTEGER, omitted JSONB,
            inferred_links INTEGER,
            duration_seconds DOUBLE PRECISION, size_bytes BIGINT, sha256 TEXT, tool_version TEXT,
            image_digest TEXT,
            CONSTRAINT pk_code_graph PRIMARY KEY (project_id, repository_id, commit_sha),
            CONSTRAINT fk_code_graph_project_id_repository_id FOREIGN KEY (project_id, repository_id)
                REFERENCES repository_binding (project_id, id) ON DELETE CASCADE,
            CONSTRAINT ck_code_graph_reason CHECK (reason IN ('connected', 'base_moved', 'task', 'manual')),
            CONSTRAINT ck_code_graph_state CHECK (state IN ('queued', 'building', 'ready', 'failed')),
            CONSTRAINT ck_code_graph_commit_sha CHECK (commit_sha ~ '^[0-9a-f]{40}$'),
            CONSTRAINT ck_code_graph_tree_sha CHECK (tree_sha IS NULL OR tree_sha ~ '^[0-9a-f]{40}$'),
            CONSTRAINT ck_code_graph_counters CHECK (attempts >= 0 AND fence >= 0)
        )
    """)
    op.execute(
        "CREATE INDEX ix_code_graph_tree ON code_graph (project_id, repository_id, tree_sha, state) "
        "WHERE tree_sha IS NOT NULL"
    )
    op.execute("""
        CREATE TABLE code_graph_request (
            project_id TEXT NOT NULL, repository_id TEXT NOT NULL, commit_sha TEXT NOT NULL,
            request_id TEXT NOT NULL,
            CONSTRAINT pk_code_graph_request PRIMARY KEY (project_id, repository_id, commit_sha, request_id),
            CONSTRAINT fk_code_graph_request_project_id_repository_id_commit_sha
                FOREIGN KEY (project_id, repository_id, commit_sha)
                REFERENCES code_graph (project_id, repository_id, commit_sha) ON DELETE CASCADE,
            CONSTRAINT fk_code_graph_request_project_id_request_id FOREIGN KEY (project_id, request_id)
                REFERENCES request (project_id, id) ON DELETE CASCADE
        )
    """)
    op.execute(
        "CREATE INDEX ix_code_graph_request_project_id_request_id "
        "ON code_graph_request (project_id, request_id)"
    )


def downgrade() -> None:
    op.drop_table("code_graph_request")
    op.drop_table("code_graph")
    op.drop_column("repository_binding", "code_map")
    op.execute("ALTER TABLE repository_binding ADD COLUMN graphify_stale BOOLEAN")
