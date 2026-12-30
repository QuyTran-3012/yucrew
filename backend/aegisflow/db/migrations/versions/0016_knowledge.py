"""Nguồn tri thức, version bất biến, quyết định và version đã đưa cho từng lượt chạy."""

from alembic import op

revision = "0016_knowledge"
down_revision = "0015_evaluations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    ALTER TABLE project ADD COLUMN knowledge_epoch INTEGER DEFAULT 0 NOT NULL,
      ADD CONSTRAINT ck_project_knowledge_epoch CHECK (knowledge_epoch >= 0);
    CREATE TABLE knowledge_source (
      id TEXT CONSTRAINT pk_knowledge_source PRIMARY KEY,
      project_id TEXT, key TEXT NOT NULL, kind TEXT NOT NULL, owner_id TEXT NOT NULL,
      stacks TEXT[] DEFAULT '{}' NOT NULL, version_low TEXT, version_high TEXT,
      served_version_id TEXT, revision INTEGER DEFAULT 1 NOT NULL,
      revoked_at TIMESTAMPTZ, revoked_reason TEXT, revoked_by TEXT,
      created_at TIMESTAMPTZ DEFAULT now() NOT NULL,
      CONSTRAINT fk_knowledge_source_project_id FOREIGN KEY (project_id) REFERENCES project(id),
      CONSTRAINT fk_knowledge_source_owner_id FOREIGN KEY (owner_id) REFERENCES actor(id),
      CONSTRAINT fk_knowledge_source_revoked_by FOREIGN KEY (revoked_by) REFERENCES actor(id),
      CONSTRAINT uq_knowledge_source_project_id_key UNIQUE (project_id, key),
      CONSTRAINT ck_knowledge_source_kind CHECK (kind IN ('corpus', 'lesson', 'promoted')),
      CONSTRAINT ck_knowledge_source_scope CHECK
        ((kind <> 'lesson' OR project_id IS NOT NULL) AND (kind <> 'promoted' OR project_id IS NULL)),
      CONSTRAINT ck_knowledge_source_version_range CHECK ((version_low IS NULL) = (version_high IS NULL)),
      CONSTRAINT ck_knowledge_source_revision CHECK (revision >= 1),
      CONSTRAINT ck_knowledge_source_revoked_reason CHECK (revoked_reason IN ('rights', 'outdated')),
      CONSTRAINT ck_knowledge_source_revoked CHECK
        ((revoked_at IS NULL) = (revoked_reason IS NULL) AND (revoked_at IS NULL) = (revoked_by IS NULL)
         AND (revoked_at IS NULL OR served_version_id IS NULL))
    );
    CREATE UNIQUE INDEX uq_knowledge_source_shared_key ON knowledge_source(key) WHERE project_id IS NULL;
    CREATE INDEX ix_knowledge_source_owner_id ON knowledge_source(owner_id);
    CREATE INDEX ix_knowledge_source_revoked_by ON knowledge_source(revoked_by);
    CREATE INDEX ix_knowledge_source_id_served_version_id ON knowledge_source(id, served_version_id);
    CREATE TABLE knowledge_version (
      id TEXT CONSTRAINT pk_knowledge_version PRIMARY KEY,
      source_id TEXT NOT NULL, number INTEGER NOT NULL, parent_id TEXT,
      title TEXT NOT NULL, tags TEXT[] DEFAULT '{}' NOT NULL, body TEXT NOT NULL, digest TEXT NOT NULL,
      status TEXT DEFAULT 'draft' NOT NULL, hold_reason TEXT, revision INTEGER DEFAULT 1 NOT NULL,
      created_at TIMESTAMPTZ DEFAULT now() NOT NULL,
      CONSTRAINT fk_knowledge_version_source_id FOREIGN KEY (source_id) REFERENCES knowledge_source(id),
      CONSTRAINT fk_knowledge_version_parent_id FOREIGN KEY (parent_id) REFERENCES knowledge_version(id),
      CONSTRAINT uq_knowledge_version_source_id_number UNIQUE (source_id, number),
      CONSTRAINT uq_knowledge_version_source_id_id UNIQUE (source_id, id),
      CONSTRAINT uq_knowledge_version_id_digest UNIQUE (id, digest),
      CONSTRAINT ck_knowledge_version_number CHECK (number >= 1 AND revision >= 1),
      CONSTRAINT ck_knowledge_version_digest CHECK (digest ~ '^[0-9a-f]{64}$'),
      CONSTRAINT ck_knowledge_version_content CHECK (title ~ '[^[:space:]]' AND body ~ '[^[:space:]]'),
      CONSTRAINT ck_knowledge_version_status
        CHECK (status IN ('draft', 'pending', 'approved', 'published', 'revoked')),
      CONSTRAINT ck_knowledge_version_hold_reason
        CHECK (length(hold_reason) BETWEEN 1 AND 500 AND hold_reason ~ '[^[:space:]]')
    );
    CREATE INDEX ix_knowledge_version_parent_id ON knowledge_version(parent_id);
    ALTER TABLE knowledge_source ADD CONSTRAINT fk_knowledge_source_id_served_version_id
      FOREIGN KEY (id, served_version_id) REFERENCES knowledge_version(source_id, id);
    CREATE TABLE knowledge_origin (
      seq BIGINT GENERATED ALWAYS AS IDENTITY CONSTRAINT pk_knowledge_origin PRIMARY KEY,
      version_id TEXT NOT NULL, path TEXT,
      project_id TEXT, request_id TEXT, merge_sha TEXT, artifact_id TEXT,
      created_at TIMESTAMPTZ DEFAULT now() NOT NULL,
      CONSTRAINT fk_knowledge_origin_version_id FOREIGN KEY (version_id) REFERENCES knowledge_version(id),
      CONSTRAINT fk_knowledge_origin_project_id_request_id
        FOREIGN KEY (project_id, request_id) REFERENCES request(project_id, id),
      CONSTRAINT uq_knowledge_origin_merge
        UNIQUE (version_id, project_id, request_id, merge_sha, artifact_id),
      CONSTRAINT ck_knowledge_origin_merge_sha CHECK (merge_sha ~ '^[0-9a-f]{40}$'),
      CONSTRAINT ck_knowledge_origin_kind CHECK
        (num_nonnulls(project_id, request_id, merge_sha, artifact_id)
         = CASE WHEN path IS NULL THEN 4 ELSE 0 END)
    );
    CREATE INDEX ix_knowledge_origin_project_id_request_id ON knowledge_origin(project_id, request_id);
    CREATE TABLE knowledge_learn_run (
      project_id TEXT NOT NULL, request_id TEXT NOT NULL, merge_sha TEXT NOT NULL,
      analyser_version TEXT NOT NULL, created_at TIMESTAMPTZ DEFAULT now() NOT NULL,
      CONSTRAINT pk_knowledge_learn_run PRIMARY KEY (project_id, request_id, merge_sha, analyser_version),
      CONSTRAINT fk_knowledge_learn_run_project_id_request_id
        FOREIGN KEY (project_id, request_id) REFERENCES request(project_id, id),
      CONSTRAINT ck_knowledge_learn_run_merge_sha CHECK (merge_sha ~ '^[0-9a-f]{40}$')
    );
    CREATE TABLE knowledge_use (
      project_id TEXT NOT NULL, attempt_id TEXT NOT NULL, version_id TEXT NOT NULL, digest TEXT NOT NULL,
      created_at TIMESTAMPTZ DEFAULT now() NOT NULL,
      CONSTRAINT pk_knowledge_use PRIMARY KEY (project_id, attempt_id, version_id),
      CONSTRAINT fk_knowledge_use_project_id_attempt_id
        FOREIGN KEY (project_id, attempt_id) REFERENCES attempt(project_id, id),
      CONSTRAINT fk_knowledge_use_version_id_digest
        FOREIGN KEY (version_id, digest) REFERENCES knowledge_version(id, digest)
    );
    CREATE INDEX ix_knowledge_use_version_id_digest ON knowledge_use(version_id, digest);
    CREATE TABLE knowledge_decision (
      seq BIGINT GENERATED ALWAYS AS IDENTITY CONSTRAINT pk_knowledge_decision PRIMARY KEY,
      version_id TEXT NOT NULL, digest TEXT NOT NULL, revision INTEGER NOT NULL,
      action TEXT NOT NULL, actor_id TEXT NOT NULL, revoke_reason TEXT,
      evaluation_run_id TEXT, accepted_unmeasured BOOLEAN DEFAULT false NOT NULL,
      created_at TIMESTAMPTZ DEFAULT now() NOT NULL,
      CONSTRAINT fk_knowledge_decision_version_id_digest
        FOREIGN KEY (version_id, digest) REFERENCES knowledge_version(id, digest),
      CONSTRAINT fk_knowledge_decision_actor_id FOREIGN KEY (actor_id) REFERENCES actor(id),
      CONSTRAINT fk_knowledge_decision_evaluation_run_id
        FOREIGN KEY (evaluation_run_id) REFERENCES evaluation_run(id),
      CONSTRAINT ck_knowledge_decision_revision CHECK (revision >= 1),
      CONSTRAINT ck_knowledge_decision_action CHECK (action IN ('approve', 'publish', 'revoke')),
      CONSTRAINT ck_knowledge_decision_revoke_reason CHECK (revoke_reason IN ('rights', 'outdated')),
      CONSTRAINT ck_knowledge_decision_revoked CHECK ((action = 'revoke') = (revoke_reason IS NOT NULL)),
      CONSTRAINT ck_knowledge_decision_measured CHECK
        ((action = 'publish') = ((evaluation_run_id IS NOT NULL) <> accepted_unmeasured)
         AND (action = 'publish' OR NOT accepted_unmeasured))
    );
    CREATE INDEX ix_knowledge_decision_version_id_digest ON knowledge_decision(version_id, digest);
    CREATE INDEX ix_knowledge_decision_actor_id ON knowledge_decision(actor_id);
    CREATE INDEX ix_knowledge_decision_evaluation_run_id ON knowledge_decision(evaluation_run_id);

    CREATE FUNCTION knowledge_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      RAISE EXCEPTION 'knowledge_immutable' USING ERRCODE = '23514';
    END $$;
    CREATE TRIGGER knowledge_origin_immutable BEFORE UPDATE OR DELETE ON knowledge_origin
      FOR EACH ROW EXECUTE FUNCTION knowledge_append_only();
    CREATE TRIGGER knowledge_learn_run_immutable BEFORE UPDATE OR DELETE ON knowledge_learn_run
      FOR EACH ROW EXECUTE FUNCTION knowledge_append_only();
    CREATE TRIGGER knowledge_use_immutable BEFORE UPDATE OR DELETE ON knowledge_use
      FOR EACH ROW EXECUTE FUNCTION knowledge_append_only();
    CREATE TRIGGER knowledge_decision_immutable BEFORE UPDATE OR DELETE ON knowledge_decision
      FOR EACH ROW EXECUTE FUNCTION knowledge_append_only();
    CREATE TRIGGER knowledge_version_kept BEFORE DELETE ON knowledge_version
      FOR EACH ROW EXECUTE FUNCTION knowledge_append_only();
    CREATE TRIGGER knowledge_source_kept BEFORE DELETE ON knowledge_source
      FOR EACH ROW EXECUTE FUNCTION knowledge_append_only();

    CREATE FUNCTION knowledge_version_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF TG_OP = 'INSERT' THEN
        IF NEW.status <> 'draft' OR NEW.revision <> 1 OR NEW.hold_reason IS NOT NULL THEN
          RAISE EXCEPTION 'knowledge_not_draft' USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
      END IF;
      IF (to_jsonb(NEW) - '{status,revision,hold_reason}'::text[])
         IS DISTINCT FROM (to_jsonb(OLD) - '{status,revision,hold_reason}'::text[]) THEN
        RAISE EXCEPTION 'knowledge_immutable' USING ERRCODE = '23514';
      END IF;
      IF NEW.revision <> OLD.revision + 1
         OR (NEW.hold_reason IS DISTINCT FROM OLD.hold_reason AND NEW.status <> 'pending')
         OR (OLD.status, NEW.status) NOT IN (
           ('draft', 'pending'), ('pending', 'approved'), ('approved', 'published'),
           ('draft', 'revoked'), ('pending', 'revoked'), ('approved', 'revoked'), ('published', 'revoked')
         ) THEN
        RAISE EXCEPTION 'knowledge_step' USING ERRCODE = '23514';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER knowledge_version_steps BEFORE INSERT OR UPDATE ON knowledge_version
      FOR EACH ROW EXECUTE FUNCTION knowledge_version_guard();

    CREATE FUNCTION knowledge_source_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF (to_jsonb(NEW) - '{served_version_id,revision,revoked_at,revoked_reason,revoked_by}'::text[])
         IS DISTINCT FROM
         (to_jsonb(OLD) - '{served_version_id,revision,revoked_at,revoked_reason,revoked_by}'::text[]) THEN
        RAISE EXCEPTION 'knowledge_immutable' USING ERRCODE = '23514';
      END IF;
      -- Nguồn đã thu hồi chỉ còn đổi được lý do, từ lỗi thời sang quyền.
      IF NEW.revision <> OLD.revision + 1 OR (OLD.revoked_at IS NOT NULL AND
         NOT (NEW.revoked_at IS NOT NULL AND OLD.revoked_reason = 'outdated'
              AND NEW.revoked_reason = 'rights'))
      THEN
        RAISE EXCEPTION 'knowledge_step' USING ERRCODE = '23514';
      END IF;
      IF NEW.served_version_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM knowledge_version WHERE id = NEW.served_version_id AND status = 'published'
      ) THEN
        RAISE EXCEPTION 'knowledge_not_published' USING ERRCODE = '23514';
      END IF;
      RETURN NEW;
    END $$;
    CREATE TRIGGER knowledge_source_steps BEFORE UPDATE ON knowledge_source
      FOR EACH ROW EXECUTE FUNCTION knowledge_source_guard();
    """)


def downgrade() -> None:
    op.execute("""
    ALTER TABLE knowledge_source DROP CONSTRAINT fk_knowledge_source_id_served_version_id;
    DROP TABLE knowledge_decision;
    DROP TABLE knowledge_use;
    DROP TABLE knowledge_learn_run;
    DROP TABLE knowledge_origin;
    DROP TABLE knowledge_version;
    DROP TABLE knowledge_source;
    DROP FUNCTION knowledge_source_guard();
    DROP FUNCTION knowledge_version_guard();
    DROP FUNCTION knowledge_append_only();
    ALTER TABLE project DROP COLUMN knowledge_epoch;
    """)
