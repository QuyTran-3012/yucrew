"""Bổ sung sổ quỹ token, khoản giữ và bảng giá."""

from alembic import op

revision = "0003_budget"
down_revision = "0002_orchestration"
branch_labels = None
depends_on = None

_UPGRADE = """
CREATE TABLE budget_fund (
    id TEXT NOT NULL,
    scope TEXT NOT NULL,
    project_id TEXT,
    scope_key TEXT NOT NULL,
    period TEXT,
    limit_tokens BIGINT,
    spent_tokens BIGINT DEFAULT 0 NOT NULL,
    held_tokens BIGINT DEFAULT 0 NOT NULL,
    alerted_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT pk_budget_fund PRIMARY KEY (id),
    CONSTRAINT fk_budget_fund_project_id FOREIGN KEY(project_id) REFERENCES project (id),
    CONSTRAINT ck_budget_fund_scope
    CHECK (scope IN ('global_day', 'project_day', 'request', 'task', 'stage')),
    CONSTRAINT ck_budget_fund_project_scope CHECK ((scope = 'global_day') = (project_id IS NULL)),
    CONSTRAINT ck_budget_fund_period_scope
    CHECK ((scope IN ('global_day', 'project_day')) = (period IS NOT NULL)),
    CONSTRAINT ck_budget_fund_counters CHECK (spent_tokens >= 0 AND held_tokens >= 0),
    CONSTRAINT ck_budget_fund_limit_tokens CHECK (limit_tokens IS NULL OR limit_tokens > 0),
    CONSTRAINT ck_budget_fund_owner CHECK (starts_with(id,
        CASE WHEN project_id IS NULL THEN 'g:'
        ELSE 'p:' || length(project_id)::text || ':' || project_id || ':' END)),
    CONSTRAINT uq_budget_fund_scope_project_id_scope_key_period
    UNIQUE NULLS  NOT DISTINCT (scope, project_id, scope_key, period)
);

CREATE INDEX ix_budget_fund_project_id_period ON budget_fund (project_id, period);

CREATE TABLE reservation (
    project_id TEXT NOT NULL,
    id TEXT NOT NULL,
    request_id TEXT,
    attempt_id TEXT,
    parent_id TEXT,
    status TEXT NOT NULL,
    reserved_tokens BIGINT NOT NULL,
    spent_tokens BIGINT DEFAULT 0 NOT NULL,
    pending_since TIMESTAMP WITH TIME ZONE,
    settled_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_reservation PRIMARY KEY (project_id, id),
    CONSTRAINT fk_reservation_project_id FOREIGN KEY(project_id) REFERENCES project (id),
    CONSTRAINT fk_reservation_project_id_request_id
    FOREIGN KEY (project_id, request_id) REFERENCES request (project_id, id),
    CONSTRAINT fk_reservation_project_id_attempt_id
    FOREIGN KEY (project_id, attempt_id) REFERENCES attempt (project_id, id),
    CONSTRAINT fk_reservation_project_id_parent_id
    FOREIGN KEY (project_id, parent_id) REFERENCES reservation (project_id, id),
    CONSTRAINT ck_reservation_status CHECK (status IN ('held', 'pending', 'settled')),
    CONSTRAINT ck_reservation_reserved_tokens CHECK (reserved_tokens > 0),
    CONSTRAINT ck_reservation_spent_tokens CHECK (spent_tokens >= 0),
    CONSTRAINT ck_reservation_settled_at CHECK (status <> 'settled' OR settled_at IS NOT NULL),
    CONSTRAINT ck_reservation_pending_since CHECK (status <> 'pending' OR pending_since IS NOT NULL)
);

CREATE INDEX ix_reservation_pending_since ON reservation (pending_since) WHERE status = 'pending';

CREATE INDEX ix_reservation_project_id_attempt_id ON reservation (project_id, attempt_id);

CREATE INDEX ix_reservation_project_id_parent_id ON reservation (project_id, parent_id);

CREATE INDEX ix_reservation_project_id_request_id ON reservation (project_id, request_id);

CREATE UNIQUE INDEX uq_reservation_main_attempt ON reservation (project_id, attempt_id)
    WHERE parent_id IS NULL;

CREATE TABLE reservation_fund (
    project_id TEXT NOT NULL,
    reservation_id TEXT NOT NULL,
    fund_id TEXT NOT NULL,
    held_tokens BIGINT DEFAULT 0 NOT NULL,
    spent_tokens BIGINT DEFAULT 0 NOT NULL,
    CONSTRAINT pk_reservation_fund PRIMARY KEY (project_id, reservation_id, fund_id),
    CONSTRAINT fk_reservation_fund_project_id_reservation_id
    FOREIGN KEY (project_id, reservation_id) REFERENCES reservation (project_id, id),
    CONSTRAINT fk_reservation_fund_fund_id FOREIGN KEY(fund_id) REFERENCES budget_fund (id),
    CONSTRAINT ck_reservation_fund_counters CHECK (held_tokens >= 0 AND spent_tokens >= 0),
    CONSTRAINT ck_reservation_fund_owner CHECK (starts_with(fund_id, 'g:') OR
        starts_with(fund_id, 'p:' || length(project_id)::text || ':' || project_id || ':'))
);

CREATE INDEX ix_reservation_fund_fund_id ON reservation_fund (fund_id);

CREATE TABLE tariff (
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    revision TEXT NOT NULL,
    effective_from TIMESTAMP WITH TIME ZONE NOT NULL,
    currency TEXT NOT NULL,
    prices JSONB NOT NULL,
    CONSTRAINT pk_tariff PRIMARY KEY (provider, model, revision),
    CONSTRAINT ck_tariff_currency CHECK (currency ~ '^[A-Z]{3}$')
);

ALTER TABLE request ADD COLUMN budget_minutes INTEGER,
    ADD CONSTRAINT ck_request_budget_minutes CHECK (budget_minutes IS NULL OR budget_minutes > 0);

ALTER TABLE usage_record
ADD COLUMN reservation_id text,
ADD COLUMN parent_id text,
ADD COLUMN adapter_namespace text,
ADD COLUMN adapter_call_key text;

ALTER TABLE usage_record ADD CONSTRAINT fk_usage_record_project_id_parent_id
    FOREIGN KEY (project_id, parent_id) REFERENCES usage_record (project_id, id);

ALTER TABLE usage_record ADD CONSTRAINT fk_usage_record_project_id_reservation_id
    FOREIGN KEY (project_id, reservation_id) REFERENCES reservation (project_id, id);

CREATE INDEX ix_usage_record_project_id_parent_id ON usage_record (project_id, parent_id);

CREATE INDEX ix_usage_record_project_id_reservation_id ON usage_record (project_id, reservation_id);

CREATE UNIQUE INDEX uq_usage_record_adapter_call ON usage_record (adapter_namespace, adapter_call_key)
    WHERE adapter_namespace IS NOT NULL AND adapter_call_key IS NOT NULL;
"""

_DOWNGRADE = """
ALTER TABLE request DROP COLUMN budget_minutes;
ALTER TABLE usage_record
    DROP COLUMN reservation_id, DROP COLUMN parent_id,
    DROP COLUMN adapter_namespace, DROP COLUMN adapter_call_key;
DROP TABLE reservation_fund;
DROP TABLE reservation;
DROP TABLE budget_fund;
DROP TABLE tariff;
"""


def _run(sql: str) -> None:
    """Dùng giao dịch và search_path của người gọi."""
    driver = op.get_bind().connection.driver_connection
    assert driver is not None
    with driver.cursor() as cursor:
        cursor.execute(sql)


def upgrade() -> None:
    _run(_UPGRADE)


def downgrade() -> None:
    _run(_DOWNGRADE)
