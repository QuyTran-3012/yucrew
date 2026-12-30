"""Thư viện stack bất biến và bằng chứng thu hồi/dùng theo project."""

from alembic import op

revision = "0020_stack_library"
down_revision = "0019_ask_manager"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # jsonb::text đo byte chưa nén, chặn trên bảo thủ; ứng dụng đo JSON chuẩn.
    op.execute(r"""
CREATE TABLE library_release (
  digest TEXT NOT NULL,
  version TEXT NOT NULL,
  content JSONB NOT NULL,
  state TEXT NOT NULL,
  revision BIGINT NOT NULL,
  created_by TEXT NOT NULL,
  created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
  approved_by TEXT,
  approved_at TIMESTAMP WITH TIME ZONE,
  receipt_digest TEXT,
  CONSTRAINT pk_library_release PRIMARY KEY (digest),
  CONSTRAINT fk_library_release_created_by FOREIGN KEY(created_by) REFERENCES actor (id),
  CONSTRAINT fk_library_release_approved_by FOREIGN KEY(approved_by) REFERENCES actor (id),
  CONSTRAINT ck_library_release_digest CHECK (digest ~ '^[0-9a-f]{64}$'),
  CONSTRAINT ck_library_release_receipt_digest CHECK (receipt_digest ~ '^[0-9a-f]{64}$'),
  CONSTRAINT ck_library_release_revision CHECK (revision > 0),
  CONSTRAINT ck_library_release_content CHECK (jsonb_typeof(content) = 'object'),
  CONSTRAINT ck_library_release_content_size CHECK (octet_length(content::text) <= 8388608),
  CONSTRAINT ck_library_release_state CHECK (state IN ('draft', 'verified', 'approved')),
  CONSTRAINT ck_library_release_receipt_required CHECK (state = 'draft' OR receipt_digest IS NOT NULL),
  CONSTRAINT ck_library_release_approval CHECK ((state = 'approved' AND approved_by IS NOT NULL AND
    approved_at IS NOT NULL) OR (state <> 'approved' AND approved_by IS NULL AND approved_at IS NULL)),
  CONSTRAINT uq_library_release_version UNIQUE (version)
);
CREATE INDEX ix_library_release_approved_by ON library_release (approved_by);
CREATE INDEX ix_library_release_created_at_digest ON library_release (created_at, digest);
CREATE INDEX ix_library_release_created_by ON library_release (created_by);
CREATE TABLE library_item (
  release_digest TEXT NOT NULL,
  item_id TEXT NOT NULL,
  item_digest TEXT NOT NULL,
  kind TEXT NOT NULL,
  source_digests JSONB NOT NULL,
  parent_digests JSONB NOT NULL,
  CONSTRAINT pk_library_item PRIMARY KEY (release_digest, item_id),
  CONSTRAINT uq_library_item_release_digest_item_id_item_digest UNIQUE (release_digest, item_id,
    item_digest),
  CONSTRAINT fk_library_item_release_digest FOREIGN KEY(release_digest) REFERENCES library_release (digest),
  CONSTRAINT ck_library_item_release_digest CHECK (release_digest ~ '^[0-9a-f]{64}$'),
  CONSTRAINT ck_library_item_item_digest CHECK (item_digest ~ '^[0-9a-f]{64}$'),
  CONSTRAINT ck_library_item_kind CHECK (kind IN ('rule', 'review', 'check', 'syntax', 'structure',
    'file_template', 'test_template', 'case')),
  CONSTRAINT ck_library_item_source_digests CHECK (jsonb_typeof(source_digests) = 'array' AND NOT
    jsonb_path_exists(source_digests, 'strict $[*] ? (@.type() != "string" || !(@ like_regex
    "^[0-9a-f]{64}$"))')),
  CONSTRAINT ck_library_item_parent_digests CHECK (jsonb_typeof(parent_digests) = 'array' AND NOT
    jsonb_path_exists(parent_digests, 'strict $[*] ? (@.type() != "string" || !(@ like_regex
    "^[0-9a-f]{64}$"))'))
);
CREATE INDEX ix_library_item_parent_digests ON library_item USING gin (parent_digests jsonb_path_ops);
CREATE INDEX ix_library_item_source_digests ON library_item USING gin (source_digests jsonb_path_ops);
CREATE TABLE library_revocation (
  source_digest TEXT NOT NULL,
  reason TEXT NOT NULL,
  revision BIGINT NOT NULL,
  actor_id TEXT NOT NULL,
  created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
  CONSTRAINT pk_library_revocation PRIMARY KEY (source_digest),
  CONSTRAINT fk_library_revocation_actor_id FOREIGN KEY(actor_id) REFERENCES actor (id),
  CONSTRAINT ck_library_revocation_source_digest CHECK (source_digest ~ '^[0-9a-f]{64}$'),
  CONSTRAINT ck_library_revocation_revision CHECK (revision > 0),
  CONSTRAINT ck_library_revocation_reason CHECK (reason IN ('outdated', 'rights'))
);
CREATE INDEX ix_library_revocation_actor_id ON library_revocation (actor_id);
CREATE TABLE library_use (
  project_id TEXT NOT NULL,
  attempt_id TEXT NOT NULL,
  release_digest TEXT NOT NULL,
  item_id TEXT NOT NULL,
  item_digest TEXT NOT NULL,
  created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
  CONSTRAINT pk_library_use PRIMARY KEY (project_id, attempt_id, release_digest, item_id),
  CONSTRAINT fk_library_use_project_id_attempt_id FOREIGN KEY(project_id, attempt_id) REFERENCES attempt
    (project_id, id),
  CONSTRAINT fk_library_use_release_digest_item_id_item_digest FOREIGN KEY(release_digest, item_id,
    item_digest) REFERENCES library_item (release_digest, item_id, item_digest),
  CONSTRAINT ck_library_use_release_digest CHECK (release_digest ~ '^[0-9a-f]{64}$'),
  CONSTRAINT ck_library_use_item_digest CHECK (item_digest ~ '^[0-9a-f]{64}$')
);
CREATE INDEX ix_library_use_item_digest_project_id_attempt_id ON library_use (item_digest, project_id,
    attempt_id);
CREATE INDEX ix_library_use_release_digest_item_id_item_digest ON library_use (release_digest, item_id,
    item_digest);
CREATE TABLE project_library_binding (
  project_id TEXT NOT NULL,
  revision BIGINT NOT NULL,
  scopes JSONB NOT NULL,
  confirmed_by TEXT NOT NULL,
  confirmed_at TIMESTAMP WITH TIME ZONE NOT NULL,
  CONSTRAINT pk_project_library_binding PRIMARY KEY (project_id),
  CONSTRAINT fk_project_library_binding_project_id FOREIGN KEY(project_id) REFERENCES project (id),
  CONSTRAINT fk_project_library_binding_confirmed_by FOREIGN KEY(confirmed_by) REFERENCES actor (id),
  CONSTRAINT ck_project_library_binding_revision CHECK (revision > 0),
  CONSTRAINT ck_project_library_binding_scopes CHECK (jsonb_typeof(scopes) = 'array'),
  CONSTRAINT ck_project_library_binding_scopes_size CHECK (octet_length(scopes::text) <= 1048576)
);
CREATE INDEX ix_project_library_binding_confirmed_by ON project_library_binding (confirmed_by);
ALTER TABLE request ADD COLUMN library_binding JSONB;
ALTER TABLE request ADD CONSTRAINT ck_request_library_binding
  CHECK (jsonb_typeof(library_binding) = 'object');
CREATE FUNCTION library_release_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'library_immutable' USING ERRCODE='23514',
      CONSTRAINT='ck_library_release_immutable';
  END IF;
  IF (NEW.digest, NEW.version, NEW.content, NEW.created_by, NEW.created_at) IS DISTINCT FROM
     (OLD.digest, OLD.version, OLD.content, OLD.created_by, OLD.created_at) THEN
    RAISE EXCEPTION 'library_immutable' USING ERRCODE='23514',
      CONSTRAINT='ck_library_release_immutable';
  END IF;
  IF OLD.state = 'approved' AND
     (NEW.state, NEW.approved_by, NEW.approved_at, NEW.receipt_digest) IS DISTINCT FROM
     (OLD.state, OLD.approved_by, OLD.approved_at, OLD.receipt_digest) THEN
    RAISE EXCEPTION 'library_approval_immutable' USING ERRCODE='23514',
      CONSTRAINT='ck_library_release_approval_immutable';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER library_release_immutable BEFORE UPDATE OR DELETE ON library_release
  FOR EACH ROW EXECUTE FUNCTION library_release_guard();
CREATE FUNCTION request_library_binding_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.library_binding IS DISTINCT FROM OLD.library_binding THEN
    RAISE EXCEPTION 'library_binding_immutable' USING ERRCODE='23514',
      CONSTRAINT='ck_request_library_binding_immutable';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER request_library_binding_immutable BEFORE UPDATE ON request
  FOR EACH ROW EXECUTE FUNCTION request_library_binding_guard();
CREATE FUNCTION library_history_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'library_immutable' USING ERRCODE='23514',
    CONSTRAINT='ck_' || TG_TABLE_NAME || '_immutable';
END $$;
CREATE TRIGGER library_item_immutable BEFORE UPDATE OR DELETE ON library_item
  FOR EACH ROW EXECUTE FUNCTION library_history_guard();
CREATE TRIGGER library_use_immutable BEFORE UPDATE OR DELETE ON library_use
  FOR EACH ROW EXECUTE FUNCTION library_history_guard();
CREATE FUNCTION library_revocation_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'library_immutable' USING ERRCODE='23514',
      CONSTRAINT='ck_library_revocation_immutable';
  END IF;
  IF TG_OP = 'UPDATE' THEN
    IF NEW.source_digest IS DISTINCT FROM OLD.source_digest OR
       NOT (OLD.reason = 'outdated' AND NEW.reason = 'rights' AND NEW.revision = OLD.revision + 1) THEN
      RAISE EXCEPTION 'library_revocation_step' USING ERRCODE='23514',
        CONSTRAINT='ck_library_revocation_step';
    END IF;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER library_revocation_steps BEFORE UPDATE OR DELETE ON library_revocation
  FOR EACH ROW EXECUTE FUNCTION library_revocation_guard();
-- Như knowledge_decision: mỗi quyết định là bằng chứng nối tiếp, không ghi đè quyết định cũ.
-- Tái dùng audit_log để giữ đúng năm bảng mới theo kế hoạch.
CREATE FUNCTION library_revocation_audit() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO audit_log (actor_id, action, detail, at) VALUES
    (NEW.actor_id, 'library.revocation', jsonb_build_object('source_digest',NEW.source_digest,
      'reason',NEW.reason,'revision',NEW.revision), NEW.created_at);
  RETURN NEW;
END $$;
CREATE TRIGGER library_revocation_audit AFTER INSERT OR UPDATE ON library_revocation
  FOR EACH ROW EXECUTE FUNCTION library_revocation_audit();
CREATE FUNCTION library_audit_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.action = 'library.revocation' THEN
    RAISE EXCEPTION 'library_audit_immutable' USING ERRCODE='23514',
      CONSTRAINT='ck_library_audit_immutable';
  END IF;
  IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER library_audit_immutable BEFORE UPDATE OR DELETE ON audit_log
  FOR EACH ROW EXECUTE FUNCTION library_audit_guard();
""")


def downgrade() -> None:
    # Theo 0019: chặn downgrade khi sẽ mất bằng chứng vận hành không dựng lại được.
    op.execute(r"""
DO $$ BEGIN
  IF EXISTS (SELECT FROM library_release WHERE state = 'approved')
     OR EXISTS (SELECT FROM library_use)
     OR EXISTS (SELECT FROM library_revocation)
     OR EXISTS (SELECT FROM project_library_binding)
     OR EXISTS (SELECT FROM request WHERE library_binding IS NOT NULL) THEN
    RAISE EXCEPTION 'library_history_present' USING ERRCODE='23514',
      CONSTRAINT='ck_library_downgrade_history';
  END IF;
END $$;
DROP TRIGGER library_audit_immutable ON audit_log;
DROP FUNCTION library_audit_guard();
DROP TRIGGER request_library_binding_immutable ON request;
DROP FUNCTION request_library_binding_guard();
ALTER TABLE request DROP CONSTRAINT ck_request_library_binding;
ALTER TABLE request DROP COLUMN library_binding;
DROP TABLE project_library_binding;
DROP TABLE library_use;
DROP TABLE library_revocation;
DROP TABLE library_item;
DROP TABLE library_release;
DROP FUNCTION library_revocation_audit();
DROP FUNCTION library_revocation_guard();
DROP FUNCTION library_history_guard();
DROP FUNCTION library_release_guard();
""")
