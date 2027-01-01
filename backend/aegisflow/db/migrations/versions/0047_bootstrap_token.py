"""Lưu metadata token tạo repository mà không đưa secret vào database."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0047_bootstrap_token"
down_revision = "0046_setup_pages"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("github_token_draft", "project_id", existing_type=sa.Text(), nullable=True)
    op.create_check_constraint(
        op.f("ck_github_token_draft_project_scope"),
        "github_token_draft",
        "(project_id IS NULL) = (purpose IN ('bootstrap_save', 'bootstrap_remove'))",
    )
    op.create_index(
        "uq_github_token_draft_bootstrap_open",
        "github_token_draft",
        ["profile_ref"],
        unique=True,
        postgresql_where=sa.text("project_id IS NULL AND state IN ('pending','checking','saving')"),
    )
    op.create_table(
        "bootstrap_token",
        sa.Column("id", sa.Text(), server_default=sa.text("'bootstrap'"), nullable=False),
        sa.Column("stored", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("stored_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("result_code", sa.Text(), nullable=True),
        sa.Column("permissions", JSONB(), nullable=True),
        sa.Column("revision", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_bootstrap_token")),
        sa.CheckConstraint("id = 'bootstrap'", name=op.f("ck_bootstrap_token_fixed_id")),
        sa.CheckConstraint("revision >= 1", name=op.f("ck_bootstrap_token_revision")),
        sa.CheckConstraint(
            "permissions IS NULL OR jsonb_typeof(permissions) = 'object'",
            name=op.f("ck_bootstrap_token_permissions_object"),
        ),
    )


def downgrade() -> None:
    op.execute("DELETE FROM github_token_draft WHERE project_id IS NULL")
    op.drop_table("bootstrap_token")
    op.drop_index("uq_github_token_draft_bootstrap_open", table_name="github_token_draft")
    op.drop_constraint(op.f("ck_github_token_draft_project_scope"), "github_token_draft", type_="check")
    op.alter_column("github_token_draft", "project_id", existing_type=sa.Text(), nullable=False)
