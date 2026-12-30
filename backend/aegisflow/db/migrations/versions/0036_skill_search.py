"""Lưu lượt tìm skill."""

from alembic import op

revision = "0036_skill_search"
down_revision = "0035_manager_case"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE skill_search (
      id TEXT NOT NULL, input JSONB NOT NULL,
      state TEXT NOT NULL DEFAULT 'queued', code TEXT, candidates JSONB NOT NULL,
      ticket JSONB, account_label TEXT, model TEXT, chosen_candidate TEXT,
      claim_owner TEXT, claim_expires_at TIMESTAMP WITH TIME ZONE,
      claim_count INTEGER NOT NULL DEFAULT 0, revision INTEGER NOT NULL DEFAULT 1,
      created_by TEXT NOT NULL, created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
      updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
      CONSTRAINT pk_skill_search PRIMARY KEY (id),
      CONSTRAINT ck_skill_search_state CHECK (state IN
        ('queued','fetching','reading','ready','failed','cancelled')),
      CONSTRAINT ck_skill_search_revision CHECK (revision > 0),
      CONSTRAINT ck_skill_search_claim_count CHECK (claim_count >= 0),
      CONSTRAINT ck_skill_search_claim CHECK ((claim_owner IS NULL) = (claim_expires_at IS NULL))
    );
    CREATE INDEX ix_skill_search_state_created_at_id ON skill_search (state, created_at, id)
    """)


def downgrade() -> None:
    op.execute("DROP TABLE skill_search")
