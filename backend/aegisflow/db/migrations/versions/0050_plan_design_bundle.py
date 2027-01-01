"""Bind plan gates and approvals to design and review artifacts."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0050_plan_design_bundle"
down_revision = "0049_assignment_effort"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("gate", sa.Column("design_bundle", JSONB(), nullable=True))
    op.add_column("approval", sa.Column("design_bundle", JSONB(), nullable=True))
    op.execute("""
        CREATE FUNCTION plan_design_bundle_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.design_bundle IS DISTINCT FROM OLD.design_bundle THEN
                RAISE EXCEPTION 'plan_design_bundle_immutable' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute("""
        CREATE TRIGGER plan_design_bundle_immutable BEFORE UPDATE ON approval
        FOR EACH ROW EXECUTE FUNCTION plan_design_bundle_immutable()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER plan_design_bundle_immutable ON approval")
    op.execute("DROP FUNCTION plan_design_bundle_immutable()")
    op.drop_column("approval", "design_bundle")
    op.drop_column("gate", "design_bundle")
