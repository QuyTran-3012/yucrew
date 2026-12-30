"""Chat có hạn lưu, sổ chi phí độc lập và kho dẫn xuất Ask Manager."""

from alembic import op

revision = "0019_ask_manager"
down_revision = "0018_agent_registry"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(r"""
ALTER TABLE budget_fund DROP CONSTRAINT ck_budget_fund_scope;
ALTER TABLE budget_fund DROP CONSTRAINT ck_budget_fund_project_scope;
ALTER TABLE budget_fund DROP CONSTRAINT ck_budget_fund_period_scope;
ALTER TABLE budget_fund ADD CONSTRAINT ck_budget_fund_scope CHECK (scope IN ('global_day', 'project_day',
    'ask_day', 'ask_question', 'request', 'task', 'stage'));
ALTER TABLE budget_fund ADD CONSTRAINT ck_budget_fund_project_scope CHECK ((scope IN ('global_day',
    'ask_day', 'ask_question')) = (project_id IS NULL));
ALTER TABLE budget_fund ADD CONSTRAINT ck_budget_fund_period_scope CHECK ((scope IN ('global_day',
    'project_day', 'ask_day')) = (period IS NOT NULL));
CREATE TABLE ask_conversation (
  id TEXT NOT NULL,
  actor_id TEXT NOT NULL,
  project_id TEXT,
  screen TEXT NOT NULL,
  title TEXT NOT NULL,
  created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
  updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
  expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
  CONSTRAINT pk_ask_conversation PRIMARY KEY (id),
  CONSTRAINT fk_ask_conversation_actor_id FOREIGN KEY(actor_id) REFERENCES actor (id),
  CONSTRAINT fk_ask_conversation_project_id FOREIGN KEY(project_id) REFERENCES project (id)
);
CREATE INDEX ix_ask_conversation_actor_id_updated_at_id ON ask_conversation (actor_id, updated_at, id);
CREATE INDEX ix_ask_conversation_expires_at_id ON ask_conversation (expires_at, id);
CREATE INDEX ix_ask_conversation_project_id ON ask_conversation (project_id);
CREATE TABLE ask_question (
  id TEXT NOT NULL,
  conversation_id TEXT NOT NULL,
  position INTEGER NOT NULL,
  kind TEXT NOT NULL,
  language TEXT NOT NULL,
  text TEXT NOT NULL,
  state TEXT NOT NULL,
  reason TEXT,
  answer JSONB,
  generation INTEGER DEFAULT 0 NOT NULL,
  worker_id TEXT,
  lease_expires_at TIMESTAMP WITH TIME ZONE,
  model TEXT,
  input_digest TEXT,
  reused_from TEXT,
  as_of TIMESTAMP WITH TIME ZONE,
  created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
  ended_at TIMESTAMP WITH TIME ZONE,
  CONSTRAINT pk_ask_question PRIMARY KEY (id),
  CONSTRAINT fk_ask_question_conversation_id FOREIGN KEY(conversation_id) REFERENCES ask_conversation (id)
    ON DELETE CASCADE,
  CONSTRAINT uq_ask_question_conversation_id_position UNIQUE (conversation_id, position),
  CONSTRAINT ck_ask_question_kind CHECK (kind IN ('chat', 'report', 'explain', 'draft', 'quick')),
  CONSTRAINT ck_ask_question_language CHECK (language IN ('en', 'vi')),
  CONSTRAINT ck_ask_question_state CHECK (state IN ('queued', 'running', 'done', 'failed', 'cancelled')),
  CONSTRAINT ck_ask_question_generation CHECK (generation >= 0),
  CONSTRAINT ck_ask_question_lease CHECK ((state = 'running' AND worker_id IS NOT NULL AND
    lease_expires_at IS NOT NULL) OR (state <> 'running' AND worker_id IS NULL AND lease_expires_at IS
    NULL)),
  CONSTRAINT ck_ask_question_ended_at CHECK ((state IN ('done', 'failed', 'cancelled')) = (ended_at IS NOT
    NULL)),
  CONSTRAINT ck_ask_question_reason CHECK (state <> 'failed' OR reason IS NOT NULL),
  CONSTRAINT ck_ask_question_answer_required CHECK (state <> 'done' OR answer IS NOT NULL),
  CONSTRAINT ck_ask_question_answer CHECK (answer IS NULL OR (jsonb_typeof(answer) = 'object' AND answer ?
    'blocks' AND jsonb_typeof(answer->'blocks') = 'array' AND NOT jsonb_path_exists(answer, '$.blocks[*] ?
    (@.type() != "object")')))
);
CREATE INDEX ix_ask_question_queued ON ask_question (created_at, id) WHERE state = 'queued';
CREATE UNIQUE INDEX uq_ask_question_running ON ask_question (state) WHERE state = 'running';
CREATE TABLE ask_question_project (
  question_id TEXT NOT NULL,
  project_id TEXT NOT NULL,
  CONSTRAINT pk_ask_question_project PRIMARY KEY (question_id, project_id),
  CONSTRAINT fk_ask_question_project_question_id FOREIGN KEY(question_id) REFERENCES ask_question (id) ON
    DELETE CASCADE,
  CONSTRAINT fk_ask_question_project_project_id FOREIGN KEY(project_id) REFERENCES project (id)
);
CREATE INDEX ix_ask_question_project_project_id ON ask_question_project (project_id);
CREATE TABLE ask_source (
  question_id TEXT NOT NULL,
  project_id TEXT,
  kind TEXT NOT NULL,
  source_id TEXT NOT NULL,
  version TEXT,
  digest TEXT,
  CONSTRAINT fk_ask_source_question_id FOREIGN KEY(question_id) REFERENCES ask_question (id) ON DELETE
    CASCADE,
  CONSTRAINT fk_ask_source_project_id FOREIGN KEY(project_id) REFERENCES project (id),
  CONSTRAINT uq_ask_source_question_id_project_id_kind_source_id_version UNIQUE NULLS NOT DISTINCT
    (question_id, project_id, kind, source_id, version)
);
CREATE INDEX ix_ask_source_project_id ON ask_source (project_id);
CREATE TABLE ask_report (
  id TEXT NOT NULL,
  question_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  project_id TEXT,
  period_start DATE NOT NULL,
  period_end DATE NOT NULL,
  request_id TEXT,
  CONSTRAINT pk_ask_report PRIMARY KEY (id),
  CONSTRAINT fk_ask_report_question_id FOREIGN KEY(question_id) REFERENCES ask_question (id) ON DELETE
    CASCADE,
  CONSTRAINT fk_ask_report_project_id FOREIGN KEY(project_id) REFERENCES project (id),
  CONSTRAINT fk_ask_report_project_id_request_id FOREIGN KEY(project_id, request_id) REFERENCES request
    (project_id, id),
  CONSTRAINT ck_ask_report_kind CHECK (kind IN ('day', 'week', 'request')),
  CONSTRAINT ck_ask_report_period CHECK (period_end >= period_start),
  CONSTRAINT ck_ask_report_request_scope CHECK ((kind = 'request') = (request_id IS NOT NULL) AND
    (request_id IS NULL OR project_id IS NOT NULL)),
  CONSTRAINT uq_ask_report_question_id UNIQUE (question_id)
);
CREATE INDEX ix_ask_report_project_id_request_id ON ask_report (project_id, request_id);
CREATE TABLE ask_report_schedule (
  id TEXT NOT NULL,
  actor_id TEXT NOT NULL,
  project_id TEXT,
  enabled BOOLEAN DEFAULT false NOT NULL,
  minute_of_day INTEGER NOT NULL,
  timezone TEXT NOT NULL,
  language TEXT NOT NULL,
  revision INTEGER DEFAULT 1 NOT NULL,
  CONSTRAINT pk_ask_report_schedule PRIMARY KEY (id),
  CONSTRAINT fk_ask_report_schedule_actor_id FOREIGN KEY(actor_id) REFERENCES actor (id),
  CONSTRAINT fk_ask_report_schedule_project_id FOREIGN KEY(project_id) REFERENCES project (id),
  CONSTRAINT uq_ask_report_schedule_actor_id_project_id UNIQUE NULLS NOT DISTINCT (actor_id, project_id),
  CONSTRAINT ck_ask_report_schedule_minute_of_day CHECK (minute_of_day BETWEEN 0 AND 1439),
  CONSTRAINT ck_ask_report_schedule_revision CHECK (revision >= 1),
  CONSTRAINT ck_ask_report_schedule_language CHECK (language IN ('en', 'vi'))
);
CREATE INDEX ix_ask_report_schedule_project_id ON ask_report_schedule (project_id);
CREATE TABLE ask_report_run (
  schedule_id TEXT NOT NULL,
  period DATE NOT NULL,
  question_id TEXT,
  CONSTRAINT pk_ask_report_run PRIMARY KEY (schedule_id, period),
  CONSTRAINT fk_ask_report_run_schedule_id FOREIGN KEY(schedule_id) REFERENCES ask_report_schedule (id),
  CONSTRAINT fk_ask_report_run_question_id FOREIGN KEY(question_id) REFERENCES ask_question (id) ON DELETE
    SET NULL
);
CREATE INDEX ix_ask_report_run_question_id ON ask_report_run (question_id);
CREATE TABLE ask_call (
  id TEXT NOT NULL,
  question_id TEXT NOT NULL,
  actor_id TEXT NOT NULL,
  number INTEGER NOT NULL,
  generation INTEGER NOT NULL,
  account_id TEXT NOT NULL,
  provider TEXT NOT NULL,
  model TEXT NOT NULL,
  tier TEXT NOT NULL,
  send_state TEXT NOT NULL,
  deadline_at TIMESTAMP WITH TIME ZONE NOT NULL,
  sent_at TIMESTAMP WITH TIME ZONE,
  status TEXT NOT NULL,
  reserved_tokens BIGINT NOT NULL,
  spent_tokens BIGINT DEFAULT 0 NOT NULL,
  usage JSONB,
  provider_call_id TEXT,
  pending_since TIMESTAMP WITH TIME ZONE,
  settled_at TIMESTAMP WITH TIME ZONE,
  created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
  CONSTRAINT pk_ask_call PRIMARY KEY (id),
  CONSTRAINT fk_ask_call_actor_id FOREIGN KEY(actor_id) REFERENCES actor (id),
  CONSTRAINT fk_ask_call_account_id FOREIGN KEY(account_id) REFERENCES runtime_account (id),
  CONSTRAINT uq_ask_call_question_id_number UNIQUE (question_id, number),
  CONSTRAINT ck_ask_call_tier CHECK (tier IN ('cheap', 'strong')),
  CONSTRAINT ck_ask_call_send_state CHECK (send_state IN ('prepared', 'sent', 'answered', 'unknown')),
  CONSTRAINT ck_ask_call_status CHECK (status IN ('held', 'pending', 'settled')),
  CONSTRAINT ck_ask_call_number CHECK (number >= 1),
  CONSTRAINT ck_ask_call_generation CHECK (generation >= 0),
  CONSTRAINT ck_ask_call_reserved_tokens CHECK (reserved_tokens > 0),
  CONSTRAINT ck_ask_call_spent_tokens CHECK (spent_tokens >= 0),
  CONSTRAINT ck_ask_call_settled_at CHECK (status <> 'settled' OR settled_at IS NOT NULL),
  CONSTRAINT ck_ask_call_pending_since CHECK (status <> 'pending' OR pending_since IS NOT NULL),
  CONSTRAINT ck_ask_call_sent_at CHECK ((send_state <> 'prepared') = (sent_at IS NOT NULL))
);
CREATE INDEX ix_ask_call_account_id ON ask_call (account_id);
CREATE INDEX ix_ask_call_actor_id ON ask_call (actor_id);
CREATE INDEX ix_ask_call_pending_since ON ask_call (pending_since) WHERE status = 'pending';
CREATE UNIQUE INDEX uq_ask_call_provider_call_id ON ask_call (provider, provider_call_id) WHERE
    provider_call_id IS NOT NULL;
CREATE TABLE ask_call_project (
  call_id TEXT NOT NULL,
  project_id TEXT NOT NULL,
  CONSTRAINT pk_ask_call_project PRIMARY KEY (call_id, project_id),
  CONSTRAINT fk_ask_call_project_call_id FOREIGN KEY(call_id) REFERENCES ask_call (id),
  CONSTRAINT fk_ask_call_project_project_id FOREIGN KEY(project_id) REFERENCES project (id)
);
CREATE INDEX ix_ask_call_project_project_id ON ask_call_project (project_id);
CREATE TABLE ask_call_fund (
  call_id TEXT NOT NULL,
  fund_id TEXT NOT NULL,
  held_tokens BIGINT DEFAULT 0 NOT NULL,
  spent_tokens BIGINT DEFAULT 0 NOT NULL,
  CONSTRAINT pk_ask_call_fund PRIMARY KEY (call_id, fund_id),
  CONSTRAINT fk_ask_call_fund_call_id FOREIGN KEY(call_id) REFERENCES ask_call (id),
  CONSTRAINT fk_ask_call_fund_fund_id FOREIGN KEY(fund_id) REFERENCES budget_fund (id),
  CONSTRAINT ck_ask_call_fund_counters CHECK (held_tokens >= 0 AND spent_tokens >= 0)
);
CREATE INDEX ix_ask_call_fund_fund_id ON ask_call_fund (fund_id);
CREATE TABLE ask_call_source (
  call_id TEXT NOT NULL,
  project_id TEXT,
  kind TEXT NOT NULL,
  source_id TEXT NOT NULL,
  version TEXT,
  digest TEXT,
  CONSTRAINT fk_ask_call_source_call_id FOREIGN KEY(call_id) REFERENCES ask_call (id),
  CONSTRAINT fk_ask_call_source_project_id FOREIGN KEY(project_id) REFERENCES project (id),
  CONSTRAINT uq_ask_call_source_call_id_project_id_kind_source_id_version UNIQUE NULLS NOT DISTINCT
    (call_id, project_id, kind, source_id, version)
);
CREATE INDEX ix_ask_call_source_project_id ON ask_call_source (project_id);
CREATE TABLE ask_library (
  id TEXT NOT NULL,
  kind TEXT NOT NULL,
  project_id TEXT,
  source_id TEXT NOT NULL,
  part INTEGER NOT NULL,
  version TEXT NOT NULL,
  digest TEXT NOT NULL,
  title TEXT NOT NULL,
  body TEXT NOT NULL,
  tags TEXT[] DEFAULT '{}' NOT NULL,
  source_at TIMESTAMP WITH TIME ZONE NOT NULL,
  withdrawn_at TIMESTAMP WITH TIME ZONE,
  CONSTRAINT pk_ask_library PRIMARY KEY (id),
  CONSTRAINT fk_ask_library_project_id FOREIGN KEY(project_id) REFERENCES project (id),
  CONSTRAINT ck_ask_library_kind CHECK (kind IN ('document', 'incident', 'decision', 'agent_change')),
  CONSTRAINT ck_ask_library_part CHECK (part >= 0),
  CONSTRAINT uq_ask_library_project_id_kind_source_id_part_version UNIQUE NULLS NOT DISTINCT (project_id,
    kind, source_id, part, version)
);
""")


def downgrade() -> None:
    op.execute(r"""
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM budget_fund WHERE scope IN ('ask_day', 'ask_question')) THEN
    RAISE EXCEPTION USING ERRCODE = '23514',
      MESSAGE = 'ask_manager_funds_present', CONSTRAINT = 'ck_ask_manager_downgrade_funds';
  END IF;
END $$;
DROP TABLE ask_library;
DROP TABLE ask_call_source;
DROP TABLE ask_call_fund;
DROP TABLE ask_call_project;
DROP TABLE ask_call;
DROP TABLE ask_report_run;
DROP TABLE ask_report_schedule;
DROP TABLE ask_report;
DROP TABLE ask_source;
DROP TABLE ask_question_project;
DROP TABLE ask_question;
DROP TABLE ask_conversation;
ALTER TABLE budget_fund DROP CONSTRAINT ck_budget_fund_scope;
ALTER TABLE budget_fund DROP CONSTRAINT ck_budget_fund_project_scope;
ALTER TABLE budget_fund DROP CONSTRAINT ck_budget_fund_period_scope;
ALTER TABLE budget_fund ADD CONSTRAINT ck_budget_fund_scope CHECK (scope IN ('global_day', 'project_day',
    'request', 'task', 'stage'));
ALTER TABLE budget_fund ADD CONSTRAINT ck_budget_fund_project_scope CHECK ((scope = 'global_day') =
    (project_id IS NULL));
ALTER TABLE budget_fund ADD CONSTRAINT ck_budget_fund_period_scope CHECK ((scope IN ('global_day',
    'project_day')) = (period IS NOT NULL));
""")
