"""Snapshot bất biến, bản ghim và nguồn đề xuất của Registry K20."""

from alembic import op

revision = "0018_agent_registry"
down_revision = "0017_accounts_quota"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(r"""
CREATE TABLE agent_snapshot (
  version TEXT NOT NULL,
  base_version TEXT NOT NULL,
  content_digest TEXT NOT NULL,
  content JSONB NOT NULL,
  subject JSONB NOT NULL,
  origin TEXT NOT NULL,
  created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
  CONSTRAINT pk_agent_snapshot PRIMARY KEY (version),
  CONSTRAINT ck_agent_snapshot_version CHECK (version ~ '^[0-9a-f]{64}$'),
  CONSTRAINT ck_agent_snapshot_base_version CHECK (base_version ~ '^[0-9a-f]{64}$'),
  CONSTRAINT ck_agent_snapshot_content_digest CHECK (content_digest ~ '^[0-9a-f]{64}$'),
  CONSTRAINT ck_agent_snapshot_content CHECK (jsonb_typeof(content) = 'object'),
  CONSTRAINT ck_agent_snapshot_subject CHECK (jsonb_typeof(subject) = 'object'),
  CONSTRAINT ck_agent_snapshot_origin CHECK (origin IN ('installed', 'edited'))
);
CREATE TABLE agent_draft (
  id TEXT NOT NULL,
  revision INTEGER DEFAULT 1 NOT NULL,
  base_version TEXT NOT NULL,
  changes JSONB NOT NULL,
  state TEXT DEFAULT 'open' NOT NULL,
  checked_digest TEXT,
  check_result JSONB,
  author_id TEXT NOT NULL,
  created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
  updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
  CONSTRAINT pk_agent_draft PRIMARY KEY (id),
  CONSTRAINT fk_agent_draft_base_version FOREIGN KEY(base_version) REFERENCES agent_snapshot (version),
  CONSTRAINT fk_agent_draft_author_id FOREIGN KEY(author_id) REFERENCES actor (id),
  CONSTRAINT ck_agent_draft_revision CHECK (revision >= 1),
  CONSTRAINT ck_agent_draft_changes CHECK (jsonb_typeof(changes) = 'object'),
  CONSTRAINT ck_agent_draft_checked_digest CHECK (checked_digest ~ '^[0-9a-f]{64}$'),
  CONSTRAINT ck_agent_draft_check_result CHECK (jsonb_typeof(check_result) = 'object'),
  CONSTRAINT ck_agent_draft_check_pair CHECK ((checked_digest IS NULL) = (check_result IS NULL)),
  CONSTRAINT ck_agent_draft_state CHECK (state IN ('open', 'checked', 'activated', 'discarded'))
);
CREATE INDEX ix_agent_draft_author_id ON agent_draft (author_id);
CREATE INDEX ix_agent_draft_base_version ON agent_draft (base_version);
CREATE TABLE agent_draft_source (
  draft_id TEXT NOT NULL,
  project_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  source_id TEXT NOT NULL,
  source_digest TEXT NOT NULL,
  CONSTRAINT pk_agent_draft_source PRIMARY KEY (draft_id, project_id, kind, source_id, source_digest),
  CONSTRAINT fk_agent_draft_source_draft_id FOREIGN KEY(draft_id) REFERENCES agent_draft (id),
  CONSTRAINT fk_agent_draft_source_project_id FOREIGN KEY(project_id) REFERENCES project (id),
  CONSTRAINT ck_agent_draft_source_kind CHECK (kind IN ('learn', 'ask', 'statistics')),
  CONSTRAINT ck_agent_draft_source_source_digest CHECK (source_digest ~ '^[0-9a-f]{64}$')
);
CREATE INDEX ix_agent_draft_source_project_id ON agent_draft_source (project_id);
CREATE TABLE agent_proposal (
  id TEXT NOT NULL,
  project_id TEXT,
  role TEXT NOT NULL,
  item TEXT NOT NULL,
  stage_id TEXT,
  change JSONB NOT NULL,
  reason TEXT NOT NULL,
  subject_version TEXT NOT NULL,
  fingerprint TEXT NOT NULL,
  state TEXT DEFAULT 'open' NOT NULL,
  reject_code TEXT,
  draft_id TEXT,
  dismissed_evidence_count INTEGER,
  revision INTEGER DEFAULT 1 NOT NULL,
  created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
  updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
  CONSTRAINT pk_agent_proposal PRIMARY KEY (id),
  CONSTRAINT fk_agent_proposal_project_id FOREIGN KEY(project_id) REFERENCES project (id),
  CONSTRAINT fk_agent_proposal_draft_id FOREIGN KEY(draft_id) REFERENCES agent_draft (id),
  CONSTRAINT uq_agent_proposal_project_id_fingerprint UNIQUE (project_id, fingerprint),
  CONSTRAINT ck_agent_proposal_subject_version CHECK (subject_version ~ '^[0-9a-f]{64}$'),
  CONSTRAINT ck_agent_proposal_fingerprint CHECK (fingerprint ~ '^[0-9a-f]{64}$'),
  CONSTRAINT ck_agent_proposal_revision CHECK (revision >= 1),
  CONSTRAINT ck_agent_proposal_dismissed_evidence_count CHECK (dismissed_evidence_count >= 0),
  CONSTRAINT ck_agent_proposal_item
  CHECK (item IN ('prompt', 'skills', 'cli_order', 'model_tier', 'token_limit', 'duration')),
  CONSTRAINT ck_agent_proposal_state CHECK (state IN ('open', 'drafted', 'dismissed', 'stale', 'rejected'))
);
CREATE INDEX ix_agent_proposal_draft_id ON agent_proposal (draft_id);
CREATE UNIQUE INDEX uq_agent_proposal_shared_fingerprint ON agent_proposal (fingerprint)
  WHERE project_id IS NULL;
CREATE TABLE agent_proposal_evidence (
  proposal_id TEXT NOT NULL,
  project_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  source_id TEXT NOT NULL,
  source_digest TEXT NOT NULL,
  CONSTRAINT pk_agent_proposal_evidence PRIMARY KEY (proposal_id, project_id, kind, source_id, source_digest),
  CONSTRAINT fk_agent_proposal_evidence_proposal_id FOREIGN KEY(proposal_id) REFERENCES agent_proposal (id),
  CONSTRAINT fk_agent_proposal_evidence_project_id FOREIGN KEY(project_id) REFERENCES project (id),
  CONSTRAINT ck_agent_proposal_evidence_kind CHECK (kind IN ('learn', 'ask', 'statistics')),
  CONSTRAINT ck_agent_proposal_evidence_source_digest CHECK (source_digest ~ '^[0-9a-f]{64}$')
);
CREATE INDEX ix_agent_proposal_evidence_project_id ON agent_proposal_evidence (project_id);
ALTER TABLE request ADD COLUMN agent_version TEXT;
ALTER TABLE request ADD CONSTRAINT fk_request_agent_version
  FOREIGN KEY (agent_version) REFERENCES agent_snapshot (version);
CREATE INDEX ix_request_agent_version ON request (agent_version);
ALTER TABLE attempt ADD COLUMN executor TEXT DEFAULT 'unknown' NOT NULL;
ALTER TABLE attempt ADD COLUMN outcome TEXT;
ALTER TABLE attempt ADD CONSTRAINT ck_attempt_executor
  CHECK (executor IN ('real', 'simulated', 'machine', 'unknown'));
ALTER TABLE attempt ADD CONSTRAINT ck_attempt_outcome
  CHECK (outcome IN ('passed', 'failed', 'cancelled', 'quota'));
ALTER TABLE attempt ADD CONSTRAINT ck_attempt_outcome_ended CHECK (outcome IS NULL OR ended_at IS NOT NULL);
CREATE INDEX ix_attempt_project_ended ON attempt (project_id, ended_at, id) WHERE ended_at IS NOT NULL;
ALTER TABLE evaluation_version ADD COLUMN snapshot_version TEXT;
ALTER TABLE evaluation_version ADD COLUMN share_confirmation JSONB;
ALTER TABLE evaluation_version ADD COLUMN unevaluated BOOLEAN;
ALTER TABLE evaluation_version ADD CONSTRAINT ck_evaluation_version_share_confirmation
  CHECK (jsonb_typeof(share_confirmation) = 'object');
ALTER TABLE evaluation_version ADD CONSTRAINT ck_evaluation_version_snapshot_version
  CHECK (snapshot_version = subject_version);
ALTER TABLE evaluation_version ADD CONSTRAINT fk_evaluation_version_snapshot_version
  FOREIGN KEY (snapshot_version) REFERENCES agent_snapshot (version);
CREATE INDEX ix_evaluation_version_snapshot_version ON evaluation_version (snapshot_version);
CREATE FUNCTION agent_snapshot_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'agent_snapshot_immutable' USING ERRCODE='23514',
    CONSTRAINT='ck_agent_snapshot_immutable';
END $$;
CREATE TRIGGER agent_snapshot_immutable BEFORE UPDATE OR DELETE ON agent_snapshot
  FOR EACH ROW EXECUTE FUNCTION agent_snapshot_guard();

CREATE FUNCTION request_agent_version_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.agent_version IS NOT NULL AND NEW.agent_version IS DISTINCT FROM OLD.agent_version THEN
    RAISE EXCEPTION 'request_agent_version_immutable' USING ERRCODE='23514',
      CONSTRAINT='ck_request_agent_version_immutable';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER request_agent_version_immutable BEFORE UPDATE ON request
  FOR EACH ROW EXECUTE FUNCTION request_agent_version_guard();

CREATE FUNCTION agent_evidence_project_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE scope_project TEXT;
BEGIN
  SELECT project_id INTO scope_project FROM agent_proposal WHERE id=NEW.proposal_id FOR SHARE;
  IF scope_project IS NOT NULL AND scope_project <> NEW.project_id THEN
    RAISE EXCEPTION 'agent_evidence_project' USING ERRCODE='23514',
      CONSTRAINT='ck_agent_proposal_evidence_project';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER agent_evidence_project BEFORE INSERT OR UPDATE ON agent_proposal_evidence
  FOR EACH ROW EXECUTE FUNCTION agent_evidence_project_guard();

CREATE FUNCTION agent_proposal_project_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.project_id IS DISTINCT FROM OLD.project_id AND NEW.project_id IS NOT NULL AND EXISTS (
    SELECT 1 FROM agent_proposal_evidence WHERE proposal_id=OLD.id AND project_id <> NEW.project_id
  ) THEN
    RAISE EXCEPTION 'agent_evidence_project' USING ERRCODE='23514',
      CONSTRAINT='ck_agent_proposal_evidence_project';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER agent_proposal_project BEFORE UPDATE ON agent_proposal
  FOR EACH ROW EXECUTE FUNCTION agent_proposal_project_guard();
""")


def downgrade() -> None:
    op.execute(r"""
DROP TRIGGER agent_proposal_project ON agent_proposal;
DROP FUNCTION agent_proposal_project_guard();
DROP TRIGGER agent_evidence_project ON agent_proposal_evidence;
DROP FUNCTION agent_evidence_project_guard();
DROP TRIGGER request_agent_version_immutable ON request;
DROP FUNCTION request_agent_version_guard();
DROP TRIGGER agent_snapshot_immutable ON agent_snapshot;
DROP FUNCTION agent_snapshot_guard();
DROP INDEX ix_attempt_project_ended;
ALTER TABLE attempt DROP CONSTRAINT ck_attempt_outcome_ended;
ALTER TABLE attempt DROP CONSTRAINT ck_attempt_outcome;
ALTER TABLE attempt DROP CONSTRAINT ck_attempt_executor;
ALTER TABLE attempt DROP COLUMN outcome;
ALTER TABLE attempt DROP COLUMN executor;
DROP INDEX ix_evaluation_version_snapshot_version;
ALTER TABLE evaluation_version DROP CONSTRAINT ck_evaluation_version_share_confirmation;
ALTER TABLE evaluation_version DROP CONSTRAINT ck_evaluation_version_snapshot_version;
ALTER TABLE evaluation_version DROP CONSTRAINT fk_evaluation_version_snapshot_version;
ALTER TABLE evaluation_version DROP COLUMN unevaluated;
ALTER TABLE evaluation_version DROP COLUMN share_confirmation;
ALTER TABLE evaluation_version DROP COLUMN snapshot_version;
DROP INDEX ix_request_agent_version;
ALTER TABLE request DROP CONSTRAINT fk_request_agent_version;
ALTER TABLE request DROP COLUMN agent_version;
DROP TABLE agent_proposal_evidence;
DROP TABLE agent_proposal;
DROP TABLE agent_draft_source;
DROP TABLE agent_draft;
DROP TABLE agent_snapshot;
""")
