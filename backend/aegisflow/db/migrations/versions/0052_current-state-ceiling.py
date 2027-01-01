"""Giữ trần ghi hiện trạng bất biến trên yêu cầu."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0052_current_state_ceiling"
down_revision = "0051_outside_stack_choice"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("request", sa.Column("current_state_ceiling", JSONB(), nullable=True))
    op.execute("""
        CREATE FUNCTION guard_current_state_ceiling() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.current_state_ceiling IS DISTINCT FROM OLD.current_state_ceiling THEN
                RAISE EXCEPTION 'current_state_ceiling_immutable';
            END IF;
            RETURN NEW;
        END $$;
        CREATE TRIGGER current_state_ceiling_immutable BEFORE UPDATE ON request
        FOR EACH ROW EXECUTE FUNCTION guard_current_state_ceiling();
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER current_state_ceiling_immutable ON request")
    op.execute("DROP FUNCTION guard_current_state_ceiling()")
    op.drop_column("request", "current_state_ceiling")
