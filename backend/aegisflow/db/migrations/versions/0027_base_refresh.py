"""Lưu bằng chứng fetch cho binding và base đã chốt của request."""

from alembic import op

revision = "0027_base_refresh"
down_revision = "0026_drop_setup_token"
branch_labels = None
depends_on = None

_ERRORS = (
    "'network_failed','auth_failed','not_found','credential_missing','transport_failed',"
    "'remote_invalid','clone_invalid','git_failed','refresh_failed','read_required'"
)


def upgrade() -> None:
    op.execute(
        "ALTER TABLE repository_binding ADD COLUMN refreshed_at TIMESTAMPTZ, "
        "ADD COLUMN refresh_error TEXT, ADD COLUMN remote_fetched_at TIMESTAMPTZ"
    )
    op.execute(
        "ALTER TABLE request ADD COLUMN base_fetched_at TIMESTAMPTZ, ADD COLUMN base_refresh_error TEXT"
    )
    op.execute(
        f"ALTER TABLE repository_binding ADD CONSTRAINT ck_repository_binding_refresh_error "
        f"CHECK (refresh_error IS NULL OR refresh_error IN ({_ERRORS}))"
    )
    op.execute(
        f"ALTER TABLE request ADD CONSTRAINT ck_request_base_refresh_error "
        f"CHECK (base_refresh_error IS NULL OR base_refresh_error IN ({_ERRORS}))"
    )
    op.execute("""UPDATE repository_binding b SET remote_fetched_at = (
        SELECT max(o.finished_at) FROM repository_operation o
        WHERE o.project_id = b.project_id AND o.repository_id = b.id
          AND o.status = 'succeeded' AND o.action IN ('clone','sync')
    )""")


def downgrade() -> None:
    op.execute("ALTER TABLE request DROP COLUMN base_fetched_at, DROP COLUMN base_refresh_error")
    op.execute(
        "ALTER TABLE repository_binding DROP COLUMN refreshed_at, DROP COLUMN refresh_error, "
        "DROP COLUMN remote_fetched_at"
    )
