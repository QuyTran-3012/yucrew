"""Lưu bộ ảnh chuẩn bất biến theo request."""

from alembic import op

revision = "0008_ui_baseline"
down_revision = "0007_merge"
branch_labels = None
depends_on = None

_UPGRADE = """
CREATE TABLE ui_baseline (
 project_id TEXT NOT NULL, id TEXT NOT NULL, request_id TEXT NOT NULL,
 source TEXT NOT NULL, base_sha TEXT NOT NULL, environment JSONB NOT NULL,
 environment_digest TEXT NOT NULL, digest TEXT NOT NULL,
 created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
 CONSTRAINT pk_ui_baseline PRIMARY KEY (project_id, id),
 CONSTRAINT fk_ui_baseline_project_id_request_id FOREIGN KEY (project_id, request_id)
 REFERENCES request (project_id, id),
 CONSTRAINT uq_ui_baseline_project_id_request_id_digest UNIQUE (project_id, request_id, digest),
 CONSTRAINT ck_ui_baseline_source CHECK (source IN ('design', 'provided', 'base')),
 CONSTRAINT ck_ui_baseline_base_sha CHECK (base_sha ~ '^[0-9a-f]{40}$'),
 CONSTRAINT ck_ui_baseline_environment_digest CHECK (environment_digest ~ '^[0-9a-f]{64}$'),
 CONSTRAINT ck_ui_baseline_digest CHECK (digest ~ '^[0-9a-f]{64}$'),
 CONSTRAINT ck_ui_baseline_environment_size CHECK (octet_length(environment::text) <= 16384)
);
CREATE TABLE ui_baseline_image (
 project_id TEXT NOT NULL, baseline_id TEXT NOT NULL, key TEXT NOT NULL, sha256 TEXT NOT NULL,
 size_bytes BIGINT NOT NULL, width INTEGER NOT NULL, height INTEGER NOT NULL,
 CONSTRAINT pk_ui_baseline_image PRIMARY KEY (project_id, baseline_id, key),
 CONSTRAINT fk_ui_baseline_image_project_id_baseline_id FOREIGN KEY (project_id, baseline_id)
 REFERENCES ui_baseline (project_id, id),
 CONSTRAINT ck_ui_baseline_image_sha256 CHECK (sha256 ~ '^[0-9a-f]{64}$'),
 CONSTRAINT ck_ui_baseline_image_size_bytes CHECK (size_bytes BETWEEN 1 AND 8388608),
 CONSTRAINT ck_ui_baseline_image_dimensions
 CHECK (width > 0 AND height > 0 AND width::bigint * height <= 40000000),
 CONSTRAINT ck_ui_baseline_image_key CHECK (length(key) <= 2000)
);
CREATE INDEX ix_ui_baseline_image_sha256 ON ui_baseline_image (sha256);
CREATE TRIGGER ui_baseline_insert_only BEFORE UPDATE OR DELETE ON ui_baseline
 FOR EACH ROW EXECUTE FUNCTION context_insert_only();
CREATE TRIGGER ui_baseline_image_insert_only BEFORE UPDATE OR DELETE ON ui_baseline_image
 FOR EACH ROW EXECUTE FUNCTION context_insert_only();
"""


def _run(sql: str) -> None:
    driver = op.get_bind().connection.driver_connection
    assert driver is not None
    with driver.cursor() as cursor:
        cursor.execute(sql)


def upgrade() -> None:
    _run(_UPGRADE)


def downgrade() -> None:
    _run("DROP TABLE ui_baseline_image; DROP TABLE ui_baseline;")
