"""Storage tài khoản, quota và bằng chứng ghim của K19."""

from alembic import op

revision = "0017_accounts_quota"
down_revision = "0016_knowledge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(r"""
CREATE TABLE runtime_box_key (
  singleton BOOLEAN CONSTRAINT pk_runtime_box_key PRIMARY KEY DEFAULT true
    CONSTRAINT ck_runtime_box_key_singleton CHECK (singleton),
  key_id TEXT NOT NULL CONSTRAINT uq_runtime_box_key_key_id UNIQUE
    CONSTRAINT ck_runtime_box_key_key_id CHECK (length(key_id) > 0),
  public_key BYTEA NOT NULL CONSTRAINT ck_runtime_box_key_public_key CHECK (octet_length(public_key) = 32),
  created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()
);
ALTER TABLE request ADD COLUMN route_rule_version TEXT;
ALTER TABLE request ADD COLUMN route_rules JSONB;
ALTER TABLE request ADD CONSTRAINT ck_request_route_rule_version
  CHECK (route_rule_version IS NULL OR length(route_rule_version) > 0);
ALTER TABLE gate ADD COLUMN enabled_clis TEXT[];
ALTER TABLE gate ADD COLUMN scope_digest TEXT;
ALTER TABLE gate ADD COLUMN config_version TEXT;
ALTER TABLE gate ADD COLUMN scope_plan_version INTEGER;
ALTER TABLE approval ADD COLUMN enabled_clis TEXT[];
ALTER TABLE approval ADD COLUMN scope_digest TEXT;
ALTER TABLE approval ADD COLUMN config_version TEXT;
ALTER TABLE approval ADD COLUMN scope_plan_version INTEGER;
ALTER TABLE attempt ADD COLUMN account_id TEXT;
ALTER TABLE attempt ADD COLUMN account_epoch INTEGER;
ALTER TABLE attempt ADD COLUMN route_reason TEXT;
ALTER TABLE attempt ADD COLUMN route_rule_version TEXT;
ALTER TABLE manager_decision ADD COLUMN attempt_id TEXT;
ALTER TABLE runtime_account ADD COLUMN kind TEXT;
ALTER TABLE runtime_account ADD COLUMN custom_origin TEXT;
ALTER TABLE runtime_account ADD COLUMN api_path TEXT;
ALTER TABLE runtime_account ADD COLUMN auth_style TEXT;
ALTER TABLE runtime_account ADD COLUMN position INTEGER DEFAULT 0 NOT NULL;
ALTER TABLE runtime_account ADD COLUMN enabled BOOLEAN DEFAULT true NOT NULL;
ALTER TABLE runtime_account ADD COLUMN needs_signin_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE runtime_account ADD COLUMN needs_signin_code TEXT;
ALTER TABLE runtime_account ADD COLUMN credential_version TEXT;
ALTER TABLE runtime_account ADD COLUMN identity_key TEXT;
ALTER TABLE runtime_account ADD COLUMN cheap_model TEXT;
ALTER TABLE runtime_account ADD COLUMN strong_model TEXT;
ALTER TABLE runtime_account ADD CONSTRAINT ck_runtime_account_model_names CHECK
  ((cheap_model IS NULL OR length(cheap_model) > 0) AND
   (strong_model IS NULL OR length(strong_model) > 0));
ALTER TABLE runtime_account ADD COLUMN revision INTEGER DEFAULT 1 NOT NULL;
ALTER TABLE runtime_account ADD COLUMN quota_exhausted_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE runtime_account ADD COLUMN quota_reset_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE runtime_account ADD COLUMN next_try_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE runtime_account ADD COLUMN rate_limited_until TIMESTAMP WITH TIME ZONE;
ALTER TABLE runtime_account ADD COLUMN probe_project_id TEXT;
ALTER TABLE runtime_account ADD COLUMN probe_attempt_id TEXT;
ALTER TABLE runtime_account ADD COLUMN probe_lease_expires_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE runtime_attempt ADD COLUMN cli TEXT;
ALTER TABLE runtime_attempt ADD COLUMN model TEXT;
ALTER TABLE runtime_attempt ADD COLUMN route_reason TEXT;
ALTER TABLE runtime_attempt ADD COLUMN route_rule_version TEXT;
ALTER TABLE request ADD CONSTRAINT ck_request_route_rule_pair CHECK ((route_rule_version IS NULL) =
  (route_rules IS NULL) AND (route_rules IS NULL OR jsonb_typeof(route_rules) = 'object' ));
ALTER TABLE gate ADD CONSTRAINT ck_gate_cli_scope CHECK (scope_digest ~ '^[0-9a-f]{64}$' AND
  length(config_version) > 0 AND scope_plan_version >= 1);
ALTER TABLE gate ADD CONSTRAINT ck_gate_cli_scope_pair CHECK
  (num_nonnulls(enabled_clis,scope_digest,config_version,scope_plan_version) IN (0,4));
ALTER TABLE gate ADD CONSTRAINT ck_gate_enabled_clis CHECK (enabled_clis <@ ARRAY[ 'claude' , 'codex'
  ]::text[] AND array_position(enabled_clis,NULL) IS NULL AND cardinality(enabled_clis) <= 2 AND
  (cardinality(enabled_clis) < 2 OR enabled_clis[1] <> enabled_clis[2]));
ALTER TABLE approval ADD CONSTRAINT ck_approval_cli_scope CHECK (scope_digest ~ '^[0-9a-f]{64}$' AND
  length(config_version) > 0 AND scope_plan_version >= 1);
ALTER TABLE approval ADD CONSTRAINT ck_approval_cli_scope_pair CHECK
  (num_nonnulls(enabled_clis,scope_digest,config_version,scope_plan_version) IN (0,4));
ALTER TABLE approval ADD CONSTRAINT ck_approval_enabled_clis CHECK (enabled_clis <@ ARRAY[ 'claude' ,
  'codex' ]::text[] AND array_position(enabled_clis,NULL) IS NULL AND cardinality(enabled_clis) <= 2 AND
  (cardinality(enabled_clis) < 2 OR enabled_clis[1] <> enabled_clis[2]));
ALTER TABLE attempt ADD CONSTRAINT ck_attempt_route_pair CHECK
  (num_nonnulls(account_id,account_epoch,route_reason,route_rule_version) = 0 OR
  (num_nonnulls(account_id,account_epoch,route_reason,route_rule_version) = 4 AND cli IN ( 'claude' ,
  'codex' ) AND cli IS NOT NULL AND model IS NOT NULL AND account_epoch >= 1));
ALTER TABLE attempt ADD CONSTRAINT fk_attempt_account_id FOREIGN KEY(account_id) REFERENCES runtime_account
  (id);
ALTER TABLE attempt ADD CONSTRAINT uq_attempt_project_id_id_generation UNIQUE (project_id, id, generation);
ALTER TABLE attempt ADD CONSTRAINT uq_attempt_project_id_request_id_id UNIQUE (project_id, request_id, id);
ALTER TABLE manager_decision ADD CONSTRAINT fk_manager_decision_project_id_request_id_attempt_id FOREIGN
  KEY(project_id, request_id, attempt_id) REFERENCES attempt (project_id, request_id, id);
ALTER TABLE runtime_account ADD CONSTRAINT ck_runtime_account_api_path CHECK (api_path ~
  '^/[^?#[:space:]\\]*$' AND api_path !~ '^//' );
ALTER TABLE runtime_account ADD CONSTRAINT ck_runtime_account_auth_style CHECK (auth_style IS NULL OR (kind
  IS NOT NULL AND kind = 'api_key' AND provider = 'anthropic' AND auth_style IN ( 'x_api_key' , 'bearer'
  )));
ALTER TABLE runtime_account ADD CONSTRAINT ck_runtime_account_credential_version CHECK (credential_version
  IS NULL OR length(credential_version) > 0);
ALTER TABLE runtime_account ADD CONSTRAINT ck_runtime_account_custom_origin CHECK (custom_origin ~
  '^https://([a-z0-9]([a-z0-9.-]*[a-z0-9])?|\[[0-9a-f:]+\])(:[1-9][0-9]{0,4})?$' );
ALTER TABLE runtime_account ADD CONSTRAINT ck_runtime_account_custom_pair CHECK ((custom_origin IS NULL AND
  api_path IS NULL) OR (custom_origin IS NOT NULL AND api_path IS NOT NULL AND kind IS NOT NULL AND kind =
  'api_key' ));
ALTER TABLE runtime_account ADD CONSTRAINT ck_runtime_account_identity_key CHECK (identity_key IS NULL OR
  length(identity_key) > 0);
ALTER TABLE runtime_account ADD CONSTRAINT ck_runtime_account_kind_provider CHECK (kind IS NULL OR (provider
  = 'anthropic' AND kind IN ( 'setup_token' , 'api_key' )) OR (provider = 'openai' AND kind IN ( 'chatgpt' ,
  'api_key' )));
ALTER TABLE runtime_account ADD CONSTRAINT ck_runtime_account_probe_pair CHECK
  (num_nonnulls(probe_project_id,probe_attempt_id,probe_lease_expires_at) IN (0,3));
ALTER TABLE runtime_account ADD CONSTRAINT ck_runtime_account_quota_pair CHECK ((quota_exhausted_at IS NULL
  AND quota_reset_at IS NULL AND next_try_at IS NULL) OR (quota_exhausted_at IS NOT NULL AND next_try_at IS
  NOT NULL));
ALTER TABLE runtime_account ADD CONSTRAINT ck_runtime_account_revision CHECK (revision >= 1 AND epoch >= 1
  AND position >= 0);
ALTER TABLE runtime_account ADD CONSTRAINT ck_runtime_account_signin_pair CHECK ((needs_signin_at IS NULL) =
  (needs_signin_code IS NULL));
ALTER TABLE runtime_account ADD CONSTRAINT fk_runtime_account_probe_project_id_probe_attempt_id FOREIGN
  KEY(probe_project_id, probe_attempt_id) REFERENCES attempt (project_id, id);
ALTER TABLE runtime_attempt ADD CONSTRAINT ck_runtime_attempt_route_pair CHECK
  (num_nonnulls(cli,model,route_reason,route_rule_version) = 0 OR
  (num_nonnulls(cli,model,route_reason,route_rule_version,account_id,account_epoch) = 6 AND cli IN (
  'claude' , 'codex' ) AND account_epoch >= 1));
CREATE INDEX ix_stage_run_quota_due ON stage_run (not_before, queued_at, project_id, id) WHERE reason =
  'quota' AND status = 'queued' ;
CREATE INDEX ix_attempt_account_id ON attempt (account_id);
CREATE INDEX ix_manager_decision_project_id_request_id_attempt_id ON manager_decision (project_id,
  request_id, attempt_id);
CREATE INDEX ix_runtime_account_due ON runtime_account (next_try_at, id) WHERE quota_exhausted_at IS NOT
  NULL;
CREATE INDEX ix_runtime_account_order ON runtime_account (provider, position, id);
CREATE INDEX ix_runtime_account_probe_due ON runtime_account (probe_lease_expires_at) WHERE probe_attempt_id
  IS NOT NULL;
CREATE INDEX ix_runtime_account_probe_project_id_probe_attempt_id ON runtime_account (probe_project_id,
  probe_attempt_id);
CREATE UNIQUE INDEX uq_runtime_account_identity ON runtime_account (provider, identity_key) WHERE status <>
  'revoked' AND identity_key IS NOT NULL;
CREATE TABLE runtime_account_model (
	account_id TEXT NOT NULL,
	model TEXT NOT NULL,
	status TEXT DEFAULT 'not_checked' NOT NULL,
	source TEXT,
	checked_at TIMESTAMP WITH TIME ZONE,
	CONSTRAINT pk_runtime_account_model PRIMARY KEY (account_id, model),
	CONSTRAINT fk_runtime_account_model_account_id FOREIGN KEY(account_id) REFERENCES runtime_account (id),
	CONSTRAINT ck_runtime_account_model_status CHECK (status IN ('available', 'not_allowed', 'not_checked')),
CONSTRAINT ck_runtime_account_model_checked_pair CHECK ((source IS NULL) = (checked_at IS NULL) AND (status
  = 'not_checked' OR checked_at IS NOT NULL))
);
CREATE TABLE runtime_cli_settings (
	cli TEXT NOT NULL,
	auto_switch BOOLEAN DEFAULT true NOT NULL,
	revision INTEGER DEFAULT 1 NOT NULL,
	CONSTRAINT pk_runtime_cli_settings PRIMARY KEY (cli),
	CONSTRAINT ck_runtime_cli_settings_cli CHECK (cli IN ('claude', 'codex')),
	CONSTRAINT ck_runtime_cli_settings_revision CHECK (revision >= 1)
);
CREATE TABLE runtime_account_import (
	provider TEXT NOT NULL,
	imported_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	account_id TEXT,
	CONSTRAINT pk_runtime_account_import PRIMARY KEY (provider),
	CONSTRAINT fk_runtime_account_import_account_id FOREIGN KEY(account_id) REFERENCES runtime_account (id),
	CONSTRAINT ck_runtime_account_import_provider CHECK (provider IN ('anthropic', 'openai'))
);
CREATE INDEX ix_runtime_account_import_account_id ON runtime_account_import (account_id);
CREATE TABLE logical_step_account (
	project_id TEXT NOT NULL,
	request_id TEXT NOT NULL,
	plan_version INTEGER DEFAULT 0 NOT NULL,
	step_index INTEGER NOT NULL,
	stage_id TEXT NOT NULL,
	pinned_cli TEXT NOT NULL,
	pinned_account_id TEXT,
	round_no INTEGER DEFAULT 1 NOT NULL,
	quota_retries INTEGER DEFAULT 0 NOT NULL,
	waiting_since TIMESTAMP WITH TIME ZONE,
	CONSTRAINT pk_logical_step_account PRIMARY KEY (project_id, request_id, plan_version, step_index),
CONSTRAINT fk_logical_step_account_project_id_request_id FOREIGN KEY(project_id, request_id) REFERENCES
  request (project_id, id),
CONSTRAINT fk_logical_step_account_pinned_account_id FOREIGN KEY(pinned_account_id) REFERENCES
  runtime_account (id),
	CONSTRAINT ck_logical_step_account_pinned_cli CHECK (pinned_cli IN ('claude', 'codex')),
CONSTRAINT ck_logical_step_account_counters CHECK (plan_version >= 0 AND step_index >= 0 AND
  round_no >= 1 AND quota_retries >= 0)
);
CREATE INDEX ix_logical_step_account_pinned_account_id ON logical_step_account (pinned_account_id);
CREATE INDEX ix_logical_step_account_waiting ON logical_step_account (pinned_account_id, waiting_since,
  project_id, request_id, plan_version, step_index);
CREATE TABLE logical_step_account_tried (
	project_id TEXT NOT NULL,
	request_id TEXT NOT NULL,
	plan_version INTEGER DEFAULT 0 NOT NULL,
	step_index INTEGER NOT NULL,
	round_no INTEGER NOT NULL,
	account_id TEXT NOT NULL,
	tried_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
CONSTRAINT pk_logical_step_account_tried PRIMARY KEY (project_id, request_id, plan_version,
  step_index, round_no,
  account_id),
CONSTRAINT fk_logical_step_account_tried_project_id_request_id_pla_a8fe FOREIGN KEY(project_id,
  request_id, plan_version, step_index) REFERENCES logical_step_account (project_id, request_id,
  plan_version, step_index),
CONSTRAINT fk_logical_step_account_tried_account_id FOREIGN KEY(account_id) REFERENCES runtime_account (id),
	CONSTRAINT ck_logical_step_account_tried_round_no CHECK (round_no >= 1)
);
CREATE INDEX ix_logical_step_account_tried_account_id ON logical_step_account_tried (account_id);
CREATE TABLE attempt_quota_outcome (
	project_id TEXT NOT NULL,
	attempt_id TEXT NOT NULL,
	generation INTEGER NOT NULL,
	kind TEXT NOT NULL,
	reset_at TIMESTAMP WITH TIME ZONE,
	source_code TEXT NOT NULL,
	account_id TEXT NOT NULL,
	account_epoch INTEGER NOT NULL,
	recorded_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	consumed_by_decision_id TEXT,
	consumed_at TIMESTAMP WITH TIME ZONE,
	CONSTRAINT pk_attempt_quota_outcome PRIMARY KEY (project_id, attempt_id, generation),
CONSTRAINT fk_attempt_quota_outcome_project_id_attempt_id_generation FOREIGN KEY(project_id, attempt_id,
  generation) REFERENCES attempt (project_id, id, generation),
	CONSTRAINT fk_attempt_quota_outcome_account_id FOREIGN KEY(account_id) REFERENCES runtime_account (id),
CONSTRAINT fk_attempt_quota_outcome_project_id_consumed_by_decision_id FOREIGN KEY(project_id,
  consumed_by_decision_id) REFERENCES manager_decision (project_id, id),
CONSTRAINT ck_attempt_quota_outcome_kind CHECK (kind IN ( 'quota' , 'rate_limit' , 'auth' ,
  'model_not_allowed' , 'unknown' , 'available' )),
	CONSTRAINT ck_attempt_quota_outcome_counters CHECK (generation >= 0 AND account_epoch >= 1),
	CONSTRAINT ck_attempt_quota_outcome_reset_kind CHECK (reset_at IS NULL OR kind IN ('quota','rate_limit')),
CONSTRAINT ck_attempt_quota_outcome_consumed_pair CHECK ((consumed_by_decision_id IS NULL) = (consumed_at IS
  NULL))
);
CREATE INDEX ix_attempt_quota_outcome_account_id ON attempt_quota_outcome (account_id);
CREATE INDEX ix_attempt_quota_outcome_pending ON attempt_quota_outcome (recorded_at) WHERE
  consumed_by_decision_id IS NULL;
CREATE INDEX ix_attempt_quota_outcome_project_id_consumed_by_decision_id ON attempt_quota_outcome
  (project_id, consumed_by_decision_id);
CREATE TABLE runtime_account_draft (
	id TEXT NOT NULL,
	owner_id TEXT NOT NULL,
	account_id TEXT,
	purpose TEXT DEFAULT 'save' NOT NULL,
	revision INTEGER DEFAULT 1 NOT NULL,
	fingerprint TEXT NOT NULL,
	credential_version TEXT NOT NULL,
	credential_ciphertext BYTEA,
	encryption_key_id TEXT,
	form JSONB NOT NULL,
	state TEXT DEFAULT 'pending' NOT NULL,
	result_code TEXT,
	result JSONB,
	checked_revision INTEGER,
	checked_fingerprint TEXT,
	consumed_at TIMESTAMP WITH TIME ZONE,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	expires_at TIMESTAMP WITH TIME ZONE DEFAULT now() + interval '10 minutes' NOT NULL,
	worker_id TEXT,
	lease_expires_at TIMESTAMP WITH TIME ZONE,
	CONSTRAINT pk_runtime_account_draft PRIMARY KEY (id),
	CONSTRAINT fk_runtime_account_draft_owner_id FOREIGN KEY(owner_id) REFERENCES actor (id),
 CONSTRAINT fk_runtime_account_draft_account_id FOREIGN KEY(account_id) REFERENCES runtime_account(id),
 CONSTRAINT ck_runtime_account_draft_purpose CHECK (purpose IN ('save','check','models')),
 CONSTRAINT ck_runtime_account_draft_purpose_account CHECK (purpose = 'save' OR (account_id IS NOT
  NULL AND state NOT IN ('saving','saved'))),
 CONSTRAINT ck_runtime_account_draft_result CHECK (result IS NULL OR (jsonb_typeof(result) =
  'object' AND octet_length(result::text) <= 65536 AND result - ARRAY['lines','models']::text[] =
  '{}'::jsonb)),
CONSTRAINT ck_runtime_account_draft_state CHECK (state IN ( 'pending' , 'checking' , 'checked' , 'saving' ,
  'saved' , 'failed' , 'expired' , 'cancelled' )),
CONSTRAINT ck_runtime_account_draft_revision CHECK (revision >= 1 AND length(fingerprint) > 0 AND
  length(credential_version) > 0),
CONSTRAINT ck_runtime_account_draft_expiry CHECK (expires_at > created_at AND expires_at <= created_at +
  interval '10 minutes' ),
CONSTRAINT ck_runtime_account_draft_ciphertext_pair CHECK ((credential_ciphertext IS NULL) =
  (encryption_key_id IS NULL)),
CONSTRAINT ck_runtime_account_draft_ciphertext_cleared CHECK (
 (credential_ciphertext IS NULL OR octet_length(credential_ciphertext) > 0) AND
 (CASE WHEN state IN ('saved','failed','expired','cancelled') OR (state = 'checked' AND purpose IN
  ('check','models')) THEN credential_ciphertext IS NULL WHEN account_id IS NULL THEN
  credential_ciphertext IS NOT NULL ELSE true END)),
CONSTRAINT ck_runtime_account_draft_checked CHECK (state NOT IN ( 'checked' , 'saving' , 'saved' ) OR
  (checked_revision IS NOT NULL AND checked_fingerprint IS NOT NULL AND result_code IS NOT NULL)),
CONSTRAINT ck_runtime_account_draft_consumed CHECK ((state IN ( 'saving' , 'saved' )) = (consumed_at IS NOT
  NULL) OR state IN ( 'failed' , 'expired' , 'cancelled' )),
	CONSTRAINT ck_runtime_account_draft_lease_pair CHECK ((worker_id IS NULL) = (lease_expires_at IS NULL)),
CONSTRAINT ck_runtime_account_draft_form CHECK (jsonb_typeof(form) = 'object' AND form - ARRAY[ 'provider' ,
  'kind' , 'label' , 'custom_origin' , 'api_path' , 'auth_style' , 'cheap_model' , 'strong_model' ]::text[]
  = '{}' ::jsonb)
);
COMMENT ON COLUMN runtime_account_draft.result IS
  'Chỉ mã, kết quả và tên model; không chứa câu trả lời khác.';
CREATE INDEX ix_runtime_account_draft_account_id ON runtime_account_draft (account_id);
CREATE INDEX ix_runtime_account_draft_due ON runtime_account_draft (state, expires_at, lease_expires_at);
CREATE INDEX ix_runtime_account_draft_owner_id ON runtime_account_draft (owner_id);
CREATE TABLE runtime_account_save_intent (
	id TEXT NOT NULL,
	draft_id TEXT NOT NULL,
	owner_id TEXT NOT NULL,
	draft_revision INTEGER NOT NULL,
	draft_fingerprint TEXT NOT NULL,
	account_id TEXT,
	target_account_id TEXT NOT NULL,
	credential_version TEXT NOT NULL,
	state TEXT DEFAULT 'intended' NOT NULL,
	worker_id TEXT,
	lease_expires_at TIMESTAMP WITH TIME ZONE,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	completed_at TIMESTAMP WITH TIME ZONE,
	result_code TEXT,
	CONSTRAINT pk_runtime_account_save_intent PRIMARY KEY (id),
	CONSTRAINT uq_runtime_account_save_intent_draft_id UNIQUE (draft_id),
CONSTRAINT fk_runtime_account_save_intent_draft_id FOREIGN KEY(draft_id) REFERENCES runtime_account_draft
  (id),
	CONSTRAINT fk_runtime_account_save_intent_owner_id FOREIGN KEY(owner_id) REFERENCES actor (id),
CONSTRAINT fk_runtime_account_save_intent_account_id FOREIGN KEY(account_id) REFERENCES runtime_account
  (id),
CONSTRAINT ck_runtime_account_save_intent_target_account CHECK (target_account_id ~ '^[0-9a-f]{32}$'
  AND (account_id IS NULL OR (target_account_id IS NOT NULL AND account_id = target_account_id))),
CONSTRAINT ck_runtime_account_save_intent_state CHECK (state IN ( 'intended' , 'file_written' , 'confirmed'
  , 'failed' )),
CONSTRAINT ck_runtime_account_save_intent_revision CHECK (draft_revision >= 1 AND length(draft_fingerprint)
  > 0 AND length(credential_version) > 0),
CONSTRAINT ck_runtime_account_save_intent_completed_pair CHECK ((state IN ( 'confirmed' , 'failed' )) =
  (completed_at IS NOT NULL) AND (state <> 'confirmed' OR account_id IS NOT NULL)),
CONSTRAINT ck_runtime_account_save_intent_lease_pair CHECK ((worker_id IS NULL) = (lease_expires_at IS
  NULL))
);
CREATE UNIQUE INDEX ix_runtime_account_save_intent_target_open ON runtime_account_save_intent
  (target_account_id) WHERE state IN ('intended','file_written');
CREATE INDEX ix_runtime_account_save_intent_account_id ON runtime_account_save_intent (account_id);
CREATE INDEX ix_runtime_account_save_intent_due ON runtime_account_save_intent (state, lease_expires_at,
  created_at);
CREATE INDEX ix_runtime_account_save_intent_owner_id ON runtime_account_save_intent (owner_id);
CREATE TABLE runtime_signin_session (
	id TEXT NOT NULL,
	owner_id TEXT NOT NULL,
	account_id TEXT,
	target_account_id TEXT,
	revision INTEGER DEFAULT 1 NOT NULL,
	cli TEXT NOT NULL,
	label TEXT NOT NULL,
	draft_id TEXT,
	draft_revision INTEGER,
	draft_fingerprint TEXT,
	state TEXT DEFAULT 'starting' NOT NULL,
	checked_link TEXT,
	device_code TEXT,
	pasted_code_ciphertext BYTEA,
	encryption_key_id TEXT,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
	worker_id TEXT,
	lease_expires_at TIMESTAMP WITH TIME ZONE,
	result_code TEXT,
	CONSTRAINT pk_runtime_signin_session PRIMARY KEY (id),
	CONSTRAINT fk_runtime_signin_session_account_id FOREIGN KEY(account_id) REFERENCES runtime_account(id),
 CONSTRAINT ck_runtime_signin_session_target_account CHECK ((target_account_id IS NULL OR
  target_account_id ~ '^[0-9a-f]{32}$') AND (state NOT IN ('checking','signed_in') OR
  target_account_id IS NOT NULL) AND (account_id IS NULL OR (target_account_id IS NOT NULL AND
  account_id = target_account_id))),
 CONSTRAINT ck_runtime_signin_session_device_code CHECK (device_code IS NULL OR (cli = 'codex' AND
  device_code ~ '^[A-Z0-9-]{4,32}$')),
	CONSTRAINT fk_runtime_signin_session_owner_id FOREIGN KEY(owner_id) REFERENCES actor (id),
	CONSTRAINT fk_runtime_signin_session_draft_id FOREIGN KEY(draft_id) REFERENCES runtime_account_draft (id),
	CONSTRAINT ck_runtime_signin_session_cli CHECK (cli IN ('claude', 'codex')),
CONSTRAINT ck_runtime_signin_session_state CHECK (state IN ( 'starting' , 'waiting' , 'checking' ,
  'signed_in' , 'expired' , 'failed' , 'cancelled' )),
	CONSTRAINT ck_runtime_signin_session_revision CHECK (revision >= 1),
CONSTRAINT ck_runtime_signin_session_draft_pair CHECK
  (num_nonnulls(draft_id,draft_revision,draft_fingerprint) IN (0,3)),
CONSTRAINT ck_runtime_signin_session_expiry CHECK (expires_at > created_at AND expires_at <= created_at +
  CASE WHEN cli = 'claude' THEN interval '10 minutes' ELSE interval '15 minutes' END),
CONSTRAINT ck_runtime_signin_session_link CHECK (checked_link ~
  '^https://[^/@?#[:space:]]+(/[^[:space:]]*)?$' ),
CONSTRAINT ck_runtime_signin_session_ciphertext_pair CHECK
  ((pasted_code_ciphertext IS NULL) = (encryption_key_id IS NULL)),
CONSTRAINT ck_runtime_signin_session_ciphertext_cleared CHECK (state IN ( 'starting' , 'waiting' ,
  'checking' ) OR (device_code IS NULL AND pasted_code_ciphertext IS NULL AND encryption_key_id
  IS NULL)),
	CONSTRAINT ck_runtime_signin_session_lease_pair CHECK ((worker_id IS NULL) = (lease_expires_at IS NULL))
);
CREATE INDEX ix_runtime_signin_session_account_id ON runtime_signin_session (account_id);
CREATE INDEX ix_runtime_signin_session_target_open ON runtime_signin_session (target_account_id)
  WHERE state IN ('starting','waiting','checking');
CREATE INDEX ix_runtime_signin_session_draft_id ON runtime_signin_session (draft_id);
CREATE INDEX ix_runtime_signin_session_due ON runtime_signin_session (state, expires_at, lease_expires_at);
CREATE INDEX ix_runtime_signin_session_owner_id ON runtime_signin_session (owner_id);
CREATE UNIQUE INDEX uq_runtime_signin_session_open ON runtime_signin_session ((true)) WHERE state IN (
  'starting' , 'waiting' , 'checking' );
UPDATE runtime_account SET kind = 'setup_token' WHERE provider = 'anthropic';
CREATE FUNCTION account_quota_evidence_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' OR (TG_OP = 'UPDATE' AND (
    (to_jsonb(NEW) - '{consumed_by_decision_id,consumed_at}'::text[])
    IS DISTINCT FROM (to_jsonb(OLD) - '{consumed_by_decision_id,consumed_at}'::text[])
    OR OLD.consumed_by_decision_id IS NOT NULL
    OR NEW.consumed_by_decision_id IS NULL OR NEW.consumed_at IS NULL))
    OR (TG_OP = 'INSERT' AND NEW.consumed_by_decision_id IS NOT NULL) THEN
RAISE EXCEPTION 'quota_evidence_immutable' USING ERRCODE= '23514' , CONSTRAINT=
  'ck_attempt_quota_outcome_immutable' ;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER attempt_quota_outcome_immutable BEFORE INSERT OR UPDATE OR DELETE ON attempt_quota_outcome
  FOR EACH ROW EXECUTE FUNCTION account_quota_evidence_guard();

CREATE FUNCTION account_route_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.route_reason IS NOT NULL THEN
      RAISE EXCEPTION 'route_immutable' USING ERRCODE='23514', CONSTRAINT='ck_attempt_route_immutable';
    END IF;
    RETURN OLD;
  END IF;
  IF (OLD.route_reason IS NOT NULL AND
      ROW(NEW.cli,NEW.model,NEW.account_id,NEW.account_epoch,NEW.route_reason,NEW.route_rule_version)
IS DISTINCT FROM
  ROW(OLD.cli,OLD.model,OLD.account_id,OLD.account_epoch,OLD.route_reason,OLD.route_rule_version))
      OR (OLD.route_reason IS NULL AND NEW.route_reason IS NOT NULL AND EXISTS (
        SELECT 1 FROM runtime_attempt WHERE project_id=OLD.project_id AND attempt_id=OLD.id)) THEN
    RAISE EXCEPTION 'route_immutable' USING ERRCODE='23514', CONSTRAINT='ck_attempt_route_immutable';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER attempt_route_immutable BEFORE UPDATE OR DELETE ON attempt
  FOR EACH ROW EXECUTE FUNCTION account_route_guard();

CREATE FUNCTION account_runtime_route_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.route_reason IS NOT NULL THEN
RAISE EXCEPTION 'runtime_route_immutable' USING ERRCODE= '23514' , CONSTRAINT=
  'ck_runtime_attempt_route_immutable' ;
    END IF;
    RETURN OLD;
  END IF;
  IF TG_OP = 'UPDATE' AND OLD.route_reason IS NOT NULL AND
      ROW(NEW.cli,NEW.model,NEW.account_id,NEW.account_epoch,NEW.route_reason,NEW.route_rule_version)
IS DISTINCT FROM
  ROW(OLD.cli,OLD.model,OLD.account_id,OLD.account_epoch,OLD.route_reason,OLD.route_rule_version) THEN
RAISE EXCEPTION 'runtime_route_immutable' USING ERRCODE= '23514' , CONSTRAINT=
  'ck_runtime_attempt_route_immutable' ;
  END IF;
  IF NEW.route_reason IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM attempt a WHERE a.project_id=NEW.project_id AND a.id=NEW.attempt_id AND
      ROW(a.cli,a.model,a.account_id,a.account_epoch,a.route_reason,a.route_rule_version)
IS NOT DISTINCT FROM
  ROW(NEW.cli,NEW.model,NEW.account_id,NEW.account_epoch,NEW.route_reason,NEW.route_rule_version)) THEN
RAISE EXCEPTION 'runtime_route_mismatch' USING ERRCODE= '23514' , CONSTRAINT=
  'ck_runtime_attempt_route_match' ;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER runtime_attempt_route_immutable BEFORE INSERT OR UPDATE OR DELETE ON runtime_attempt
  FOR EACH ROW EXECUTE FUNCTION account_runtime_route_guard();

CREATE FUNCTION account_request_rule_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.route_rule_version IS NOT NULL AND ROW(NEW.route_rule_version,NEW.route_rules)
      IS DISTINCT FROM ROW(OLD.route_rule_version,OLD.route_rules) THEN
RAISE EXCEPTION 'request_rule_immutable' USING ERRCODE= '23514' , CONSTRAINT=
  'ck_request_route_rule_immutable' ;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER request_route_rule_immutable BEFORE UPDATE ON request
  FOR EACH ROW EXECUTE FUNCTION account_request_rule_guard();

CREATE FUNCTION account_logical_step_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' OR NEW.pinned_cli <> OLD.pinned_cli
OR ROW(NEW.project_id,NEW.request_id,NEW.plan_version,NEW.step_index,NEW.stage_id) IS DISTINCT FROM
  ROW(OLD.project_id,OLD.request_id,OLD.plan_version,OLD.step_index,OLD.stage_id)
     OR NEW.round_no < OLD.round_no OR NEW.quota_retries < OLD.quota_retries THEN
RAISE EXCEPTION 'logical_step_pinned' USING ERRCODE= '23514' , CONSTRAINT= 'ck_logical_step_account_pinned'
  ;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER logical_step_account_pinned BEFORE UPDATE OR DELETE ON logical_step_account
  FOR EACH ROW EXECUTE FUNCTION account_logical_step_guard();

CREATE FUNCTION account_tried_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
RAISE EXCEPTION 'tried_immutable' USING ERRCODE= '23514' , CONSTRAINT=
  'ck_logical_step_account_tried_immutable' ;
END $$;
CREATE TRIGGER logical_step_account_tried_immutable BEFORE UPDATE OR DELETE ON logical_step_account_tried
  FOR EACH ROW EXECUTE FUNCTION account_tried_guard();

CREATE FUNCTION account_signin_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
IF
  ROW(NEW.owner_id,NEW.cli,NEW.label,NEW.draft_id,NEW.draft_revision,NEW.draft_fingerprint,NEW.created_at,NEW.expires_at)
IS DISTINCT FROM
  ROW(OLD.owner_id,OLD.cli,OLD.label,OLD.draft_id,OLD.draft_revision,OLD.draft_fingerprint,OLD.created_at,OLD.expires_at)
  OR (OLD.target_account_id IS NOT NULL AND NEW.target_account_id IS DISTINCT FROM OLD.target_account_id)
  OR (OLD.account_id IS NOT NULL AND NEW.account_id IS DISTINCT FROM OLD.account_id)
  THEN
RAISE EXCEPTION 'signin_binding_immutable' USING ERRCODE= '23514' , CONSTRAINT=
  'ck_runtime_signin_session_binding' ;
  END IF;
  IF NEW.state <> OLD.state AND (NEW.revision <> OLD.revision+1 OR NOT (
    (OLD.state='starting' AND NEW.state IN ('waiting','checking','expired','failed','cancelled')) OR
    (OLD.state='waiting' AND NEW.state IN ('checking','expired','failed','cancelled')) OR
    (OLD.state='checking' AND NEW.state IN ('signed_in','expired','failed','cancelled')))) THEN
RAISE EXCEPTION 'signin_forward_only' USING ERRCODE= '23514' , CONSTRAINT=
  'ck_runtime_signin_session_forward' ;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER runtime_signin_session_forward BEFORE UPDATE ON runtime_signin_session
  FOR EACH ROW EXECUTE FUNCTION account_signin_guard();

CREATE FUNCTION account_draft_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.state <> OLD.state AND (NEW.revision <> OLD.revision+1 OR NOT (
    (OLD.state='pending' AND NEW.state IN ('checking','failed','expired','cancelled')) OR
    (OLD.state='checking' AND NEW.state IN ('checked','failed','expired','cancelled')) OR
    (OLD.state='checked' AND NEW.state IN ('saving','saved','failed','expired','cancelled')) OR
    (OLD.state='saving' AND NEW.state IN ('saved','failed')))) THEN
RAISE EXCEPTION 'draft_forward_only' USING ERRCODE= '23514' , CONSTRAINT= 'ck_runtime_account_draft_forward'
  ;
  END IF;
  IF ROW(NEW.owner_id,NEW.account_id,NEW.purpose,NEW.fingerprint,NEW.form,NEW.credential_version,
  NEW.created_at,NEW.expires_at)
IS DISTINCT FROM
  ROW(OLD.owner_id,OLD.account_id,OLD.purpose,OLD.fingerprint,OLD.form,OLD.credential_version,
  OLD.created_at,OLD.expires_at)
    OR (OLD.consumed_at IS NOT NULL AND NEW.consumed_at IS DISTINCT FROM OLD.consumed_at) THEN
RAISE EXCEPTION 'draft_binding_immutable' USING ERRCODE= '23514' , CONSTRAINT=
  'ck_runtime_account_draft_binding' ;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER runtime_account_draft_forward BEFORE UPDATE ON runtime_account_draft
  FOR EACH ROW EXECUTE FUNCTION account_draft_guard();

CREATE FUNCTION account_save_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP='INSERT' THEN
    PERFORM 1 FROM runtime_account_draft WHERE id=NEW.draft_id AND owner_id=NEW.owner_id
      AND fingerprint=NEW.draft_fingerprint AND checked_fingerprint=NEW.draft_fingerprint
      AND checked_revision=NEW.draft_revision AND credential_version=NEW.credential_version
      AND purpose='save' AND state IN ('checked','saving') AND expires_at > now()
      AND result_code='ok' AND (account_id IS NULL OR account_id=NEW.target_account_id)
      FOR UPDATE;
    IF NOT FOUND THEN
RAISE EXCEPTION 'save_check_mismatch' USING ERRCODE= '23514' , CONSTRAINT=
  'ck_runtime_account_save_intent_check' ;
    END IF;
  ELSE
IF
  ROW(NEW.id,NEW.draft_id,NEW.owner_id,NEW.draft_revision,NEW.draft_fingerprint,NEW.credential_version,NEW.target_account_id,NEW.created_at)
IS DISTINCT FROM
  ROW(OLD.id,OLD.draft_id,OLD.owner_id,OLD.draft_revision,OLD.draft_fingerprint,OLD.credential_version,OLD.target_account_id,OLD.created_at)
      OR (OLD.account_id IS NOT NULL AND NEW.account_id IS DISTINCT FROM OLD.account_id) THEN
RAISE EXCEPTION 'save_binding_immutable' USING ERRCODE= '23514' , CONSTRAINT=
  'ck_runtime_account_save_intent_binding' ;
    END IF;
    IF NEW.state <> OLD.state AND NOT (
      (OLD.state='intended' AND NEW.state IN ('file_written','failed')) OR
      (OLD.state='file_written' AND NEW.state IN ('confirmed','failed'))) THEN
RAISE EXCEPTION 'save_forward_only' USING ERRCODE= '23514' , CONSTRAINT=
  'ck_runtime_account_save_intent_forward' ;
    END IF;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER runtime_account_save_intent_forward BEFORE INSERT OR UPDATE ON runtime_account_save_intent
  FOR EACH ROW EXECUTE FUNCTION account_save_guard();

CREATE FUNCTION account_approval_scope_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF ROW(NEW.enabled_clis,NEW.scope_digest,NEW.config_version,NEW.scope_plan_version)
    IS DISTINCT FROM ROW(OLD.enabled_clis,OLD.scope_digest,OLD.config_version,OLD.scope_plan_version) THEN
RAISE EXCEPTION 'approval_scope_immutable' USING ERRCODE= '23514' , CONSTRAINT=
  'ck_approval_cli_scope_immutable' ;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER approval_cli_scope_immutable BEFORE UPDATE ON approval
  FOR EACH ROW EXECUTE FUNCTION account_approval_scope_guard();
CREATE FUNCTION account_gate_scope_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF ROW(NEW.enabled_clis,NEW.scope_digest,NEW.config_version,NEW.scope_plan_version)
    IS DISTINCT FROM ROW(OLD.enabled_clis,OLD.scope_digest,OLD.config_version,OLD.scope_plan_version)
    AND NEW.revision <= OLD.revision THEN
    RAISE EXCEPTION 'gate_scope_revision' USING ERRCODE='23514', CONSTRAINT='ck_gate_cli_scope_revision';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER gate_cli_scope_revision BEFORE UPDATE ON gate
  FOR EACH ROW EXECUTE FUNCTION account_gate_scope_guard();
CREATE FUNCTION account_keep_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'account_record_kept' USING ERRCODE='23514', CONSTRAINT=TG_ARGV[0];
END $$;
CREATE TRIGGER runtime_account_save_intent_kept BEFORE DELETE ON runtime_account_save_intent
  FOR EACH ROW EXECUTE FUNCTION account_keep_guard('ck_runtime_account_save_intent_kept');
CREATE TRIGGER runtime_account_import_immutable BEFORE UPDATE OR DELETE ON runtime_account_import
  FOR EACH ROW EXECUTE FUNCTION account_keep_guard('ck_runtime_account_import_immutable');
    """)


def downgrade() -> None:
    op.execute("""
DROP TRIGGER gate_cli_scope_revision ON gate;
DROP FUNCTION account_gate_scope_guard();
DROP TRIGGER attempt_route_immutable ON attempt;
DROP FUNCTION account_route_guard();
DROP TRIGGER runtime_attempt_route_immutable ON runtime_attempt;
DROP FUNCTION account_runtime_route_guard();
DROP TRIGGER request_route_rule_immutable ON request;
DROP FUNCTION account_request_rule_guard();
DROP TRIGGER approval_cli_scope_immutable ON approval;
DROP FUNCTION account_approval_scope_guard();
DROP TABLE runtime_signin_session;
DROP TABLE runtime_account_save_intent;
DROP TABLE runtime_account_draft;
DROP TABLE runtime_box_key;
DROP TABLE attempt_quota_outcome;
DROP TABLE logical_step_account_tried;
DROP TABLE logical_step_account;
DROP TABLE runtime_account_import;
DROP TABLE runtime_cli_settings;
DROP TABLE runtime_account_model;
ALTER TABLE attempt DROP CONSTRAINT fk_attempt_account_id;
ALTER TABLE manager_decision DROP CONSTRAINT fk_manager_decision_project_id_request_id_attempt_id;
ALTER TABLE runtime_account DROP CONSTRAINT fk_runtime_account_probe_project_id_probe_attempt_id;
ALTER TABLE request DROP CONSTRAINT ck_request_route_rule_pair;
DROP INDEX ix_stage_run_quota_due;
ALTER TABLE gate DROP CONSTRAINT ck_gate_enabled_clis;
ALTER TABLE gate DROP CONSTRAINT ck_gate_cli_scope;
ALTER TABLE gate DROP CONSTRAINT ck_gate_cli_scope_pair;
ALTER TABLE approval DROP CONSTRAINT ck_approval_cli_scope_pair;
ALTER TABLE approval DROP CONSTRAINT ck_approval_enabled_clis;
ALTER TABLE approval DROP CONSTRAINT ck_approval_cli_scope;
ALTER TABLE attempt DROP CONSTRAINT uq_attempt_project_id_request_id_id;
ALTER TABLE attempt DROP CONSTRAINT uq_attempt_project_id_id_generation;
ALTER TABLE attempt DROP CONSTRAINT ck_attempt_route_pair;
DROP INDEX ix_attempt_account_id;
DROP INDEX ix_manager_decision_project_id_request_id_attempt_id;
ALTER TABLE runtime_account DROP CONSTRAINT ck_runtime_account_signin_pair;
ALTER TABLE runtime_account DROP CONSTRAINT ck_runtime_account_probe_pair;
ALTER TABLE runtime_account DROP CONSTRAINT ck_runtime_account_custom_origin;
ALTER TABLE runtime_account DROP CONSTRAINT ck_runtime_account_credential_version;
ALTER TABLE runtime_account DROP CONSTRAINT ck_runtime_account_kind_provider;
ALTER TABLE runtime_account DROP CONSTRAINT ck_runtime_account_api_path;
ALTER TABLE runtime_account DROP CONSTRAINT ck_runtime_account_quota_pair;
ALTER TABLE runtime_account DROP CONSTRAINT ck_runtime_account_identity_key;
ALTER TABLE runtime_account DROP CONSTRAINT ck_runtime_account_auth_style;
ALTER TABLE runtime_account DROP CONSTRAINT ck_runtime_account_custom_pair;
ALTER TABLE runtime_account DROP CONSTRAINT ck_runtime_account_revision;
DROP INDEX ix_runtime_account_probe_project_id_probe_attempt_id;
DROP INDEX uq_runtime_account_identity;
DROP INDEX ix_runtime_account_order;
DROP INDEX ix_runtime_account_due;
DROP INDEX ix_runtime_account_probe_due;
ALTER TABLE runtime_attempt DROP CONSTRAINT ck_runtime_attempt_route_pair;
ALTER TABLE runtime_attempt DROP COLUMN route_rule_version;
ALTER TABLE runtime_attempt DROP COLUMN route_reason;
ALTER TABLE runtime_attempt DROP COLUMN model;
ALTER TABLE runtime_attempt DROP COLUMN cli;
ALTER TABLE runtime_account DROP COLUMN probe_lease_expires_at;
ALTER TABLE runtime_account DROP COLUMN probe_attempt_id;
ALTER TABLE runtime_account DROP COLUMN probe_project_id;
ALTER TABLE runtime_account DROP COLUMN rate_limited_until;
ALTER TABLE runtime_account DROP COLUMN next_try_at;
ALTER TABLE runtime_account DROP COLUMN quota_reset_at;
ALTER TABLE runtime_account DROP COLUMN quota_exhausted_at;
ALTER TABLE runtime_account DROP COLUMN revision;
ALTER TABLE runtime_account DROP COLUMN strong_model;
ALTER TABLE runtime_account DROP COLUMN cheap_model;
ALTER TABLE runtime_account DROP COLUMN identity_key;
ALTER TABLE runtime_account DROP COLUMN credential_version;
ALTER TABLE runtime_account DROP COLUMN needs_signin_code;
ALTER TABLE runtime_account DROP COLUMN needs_signin_at;
ALTER TABLE runtime_account DROP COLUMN enabled;
ALTER TABLE runtime_account DROP COLUMN position;
ALTER TABLE runtime_account DROP COLUMN auth_style;
ALTER TABLE runtime_account DROP COLUMN api_path;
ALTER TABLE runtime_account DROP COLUMN custom_origin;
ALTER TABLE runtime_account DROP COLUMN kind;
ALTER TABLE manager_decision DROP COLUMN attempt_id;
ALTER TABLE attempt DROP COLUMN route_rule_version;
ALTER TABLE attempt DROP COLUMN route_reason;
ALTER TABLE attempt DROP COLUMN account_epoch;
ALTER TABLE attempt DROP COLUMN account_id;
ALTER TABLE approval DROP COLUMN scope_plan_version;
ALTER TABLE approval DROP COLUMN config_version;
ALTER TABLE approval DROP COLUMN scope_digest;
ALTER TABLE approval DROP COLUMN enabled_clis;
ALTER TABLE gate DROP COLUMN scope_plan_version;
ALTER TABLE gate DROP COLUMN config_version;
ALTER TABLE gate DROP COLUMN scope_digest;
ALTER TABLE gate DROP COLUMN enabled_clis;
ALTER TABLE request DROP COLUMN route_rules;
ALTER TABLE request DROP COLUMN route_rule_version;
DROP FUNCTION account_quota_evidence_guard();
DROP FUNCTION account_logical_step_guard();
DROP FUNCTION account_tried_guard();
DROP FUNCTION account_signin_guard();
DROP FUNCTION account_draft_guard();
DROP FUNCTION account_save_guard();
DROP FUNCTION account_keep_guard();
    """)
