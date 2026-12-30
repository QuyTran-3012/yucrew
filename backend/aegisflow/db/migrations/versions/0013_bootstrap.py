"""Ý định bootstrap và thứ tự thao tác được bảo vệ tại DB."""

from alembic import op

revision = "0013_bootstrap"
down_revision = "0012_dependencies"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE TABLE bootstrap_intent (
      id TEXT CONSTRAINT pk_bootstrap_intent PRIMARY KEY,
      template_id TEXT NOT NULL, template_version TEXT NOT NULL,
      profile TEXT NOT NULL, options JSONB NOT NULL, preview_digest TEXT NOT NULL,
      owner_login TEXT NOT NULL, name TEXT NOT NULL, visibility TEXT NOT NULL,
      default_branch TEXT NOT NULL, seed_path TEXT NOT NULL, seed_digest TEXT NOT NULL,
      seed_size BIGINT NOT NULL, allowed_operations TEXT[] DEFAULT '{}' NOT NULL,
      actor_id TEXT NOT NULL, command_key TEXT NOT NULL,
      created_at TIMESTAMPTZ DEFAULT now() NOT NULL, status TEXT NOT NULL, stop_code TEXT,
      CONSTRAINT fk_bootstrap_intent_actor_id FOREIGN KEY (actor_id) REFERENCES actor(id),
      CONSTRAINT uq_bootstrap_intent_actor_id_command_key UNIQUE (actor_id, command_key),
      CONSTRAINT ck_bootstrap_intent_visibility CHECK (visibility IN ('private', 'public')),
      CONSTRAINT ck_bootstrap_intent_status CHECK (status IN ('agreed', 'active', 'done', 'stopped')),
      CONSTRAINT ck_bootstrap_intent_seed_size CHECK (seed_size >= 0),
      CONSTRAINT ck_bootstrap_intent_allowed_operations CHECK
        (allowed_operations <@ ARRAY['create_repository','create_seed']::text[])
    );
    CREATE INDEX ix_bootstrap_intent_actor_id ON bootstrap_intent(actor_id);
    CREATE UNIQUE INDEX uq_bootstrap_intent_live_target
      ON bootstrap_intent(lower(owner_login), lower(name)) WHERE status <> 'stopped';
    CREATE TABLE bootstrap_operation (
      intent_id TEXT NOT NULL, kind TEXT NOT NULL, status TEXT NOT NULL,
      receipt JSONB, created_at TIMESTAMPTZ DEFAULT now() NOT NULL, settled_at TIMESTAMPTZ,
      CONSTRAINT pk_bootstrap_operation PRIMARY KEY (intent_id, kind),
      CONSTRAINT fk_bootstrap_operation_intent_id FOREIGN KEY (intent_id) REFERENCES bootstrap_intent(id),
      CONSTRAINT ck_bootstrap_operation_kind CHECK (kind IN ('create_repository', 'create_seed')),
      CONSTRAINT ck_bootstrap_operation_status
        CHECK (status IN ('intended', 'confirmed', 'failed', 'unknown'))
    );
    CREATE FUNCTION bootstrap_agreement_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF (to_jsonb(NEW) - 'status' - 'stop_code') IS DISTINCT FROM
         (to_jsonb(OLD) - 'status' - 'stop_code') THEN
        RAISE EXCEPTION 'bootstrap_immutable' USING ERRCODE = '23514';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER bootstrap_agreement_immutable BEFORE UPDATE ON bootstrap_intent
      FOR EACH ROW EXECUTE FUNCTION bootstrap_agreement_guard();
    CREATE FUNCTION bootstrap_operation_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE target TEXT; operation TEXT;
    BEGIN
      IF TG_OP = 'UPDATE' AND (NEW.intent_id <> OLD.intent_id OR NEW.kind <> OLD.kind) THEN
        RAISE EXCEPTION 'bootstrap_operation_immutable' USING ERRCODE = '23514';
      END IF;
      IF TG_OP = 'DELETE' THEN target := OLD.intent_id; operation := OLD.kind;
      ELSE target := NEW.intent_id; operation := NEW.kind; END IF;
      PERFORM 1 FROM bootstrap_intent WHERE id = target FOR UPDATE;
      IF operation = 'create_seed' AND TG_OP <> 'DELETE' AND NOT EXISTS (
        SELECT 1 FROM bootstrap_operation WHERE intent_id = target
          AND kind = 'create_repository' AND status = 'confirmed'
      ) THEN
        RAISE EXCEPTION 'bootstrap_repository_unconfirmed' USING ERRCODE = '23514';
      END IF;
      IF operation = 'create_repository' AND
         (TG_OP = 'DELETE' OR NEW.status <> 'confirmed') AND EXISTS (
        SELECT 1 FROM bootstrap_operation WHERE intent_id = target AND kind = 'create_seed'
      ) THEN
        RAISE EXCEPTION 'bootstrap_seed_exists' USING ERRCODE = '23514';
      END IF;
      IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER bootstrap_operation_order BEFORE INSERT OR UPDATE OR DELETE ON bootstrap_operation
      FOR EACH ROW EXECUTE FUNCTION bootstrap_operation_guard();
    """)


def downgrade() -> None:
    op.execute("""
    DROP TABLE bootstrap_operation;
    DROP FUNCTION bootstrap_operation_guard();
    DROP TABLE bootstrap_intent;
    DROP FUNCTION bootstrap_agreement_guard();
    """)
