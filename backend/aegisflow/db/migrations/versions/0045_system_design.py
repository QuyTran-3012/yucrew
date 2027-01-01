"""Lưu lựa chọn và phạm vi thiết kế cho request mới."""

from alembic import op

revision = "0045_system_design"
down_revision = "0044_code_map_settings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE request ADD COLUMN design_choice text, ADD COLUMN design_scope text, "
        "ADD COLUMN intake_facts jsonb, ADD COLUMN design_review_state text, "
        "ADD COLUMN design_review_repaired_digest text"
    )
    op.execute(
        "ALTER TABLE request ADD CONSTRAINT ck_request_design_choice "
        "CHECK (design_choice IN ('auto', 'always', 'skip'))"
    )
    op.execute(
        "ALTER TABLE request ADD CONSTRAINT ck_request_design_scope "
        "CHECK (design_scope IN ('none', 'delta', 'full'))"
    )
    op.execute(
        "ALTER TABLE request ADD CONSTRAINT ck_request_intake_facts "
        "CHECK (jsonb_typeof(intake_facts) = 'object')"
    )
    op.execute(
        "ALTER TABLE request ADD CONSTRAINT ck_request_design_review_state "
        "CHECK (design_review_state IN ('pending', 'reviewed', 'unreviewed'))"
    )
    op.execute(
        "ALTER TABLE request ADD CONSTRAINT ck_request_design_review_repaired_digest "
        "CHECK (design_review_repaired_digest IS NULL OR design_review_repaired_digest ~ '^[0-9a-f]{64}$')"
    )


def downgrade() -> None:
    op.execute(
        "DO $$ BEGIN "
        "IF EXISTS (SELECT 1 FROM request r "
        "WHERE r.design_choice IS NOT NULL AND r.workflow IN ('feature','ui-feature','refactor') "
        "AND r.status NOT IN ('cancelled','merged') ) THEN "
        "RAISE EXCEPTION 'cannot downgrade 0045 while an unfinished system design request remains'; "
        "END IF; END $$"
    )
    op.execute(
        "ALTER TABLE request DROP COLUMN design_review_repaired_digest, DROP COLUMN design_review_state, "
        "DROP COLUMN intake_facts, DROP COLUMN design_scope, DROP COLUMN design_choice"
    )
