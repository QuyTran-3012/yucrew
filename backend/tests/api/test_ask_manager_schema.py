"""Schema Ask Manager: nâng cấp, ràng buộc, tranh chấp và giữ sổ chi phí."""

import json

import pytest
from alembic import command
from sqlalchemy.exc import IntegrityError

from aegisflow.contracts.usage import UsageRecord
from aegisflow.db.migrate import alembic_config, migrate, schema_report
from aegisflow.usage.funds import SCOPES, make_fund, ordered
from tests.api import test_agents_schema
from tests.api.test_accounts_schema import _account, _constraint, _race, _sql
from tests.api.test_agents_schema import VERSION, _reject, _rows

agents_legacy = test_agents_schema.legacy


@pytest.fixture
def old(agents_legacy):
    conn = agents_legacy
    migrate(conn, "0018_agent_registry")
    _sql(conn, "INSERT INTO agent_snapshot VALUES (:v,:v,:v,'{}','{}','installed',now())", v=VERSION)
    _sql(
        conn,
        "INSERT INTO budget_fund (id,scope,scope_key,period) VALUES "
        "('g:old','global_day','day','2026-12-27')",
    )
    _sql(
        conn,
        "INSERT INTO reservation (project_id,id,attempt_id,status,reserved_tokens) "
        "VALUES ('p','reserved','finished','held',100)",
    )
    _sql(
        conn,
        "INSERT INTO reservation_fund (project_id,reservation_id,fund_id,held_tokens) "
        "VALUES ('p','reserved','g:old',100)",
    )
    payload = UsageRecord(
        provider="openai",
        source_namespace="fixture",
        provider_call_id="old-call",
        input_total=20,
        output_total=10,
    )
    _sql(
        conn,
        "INSERT INTO usage_record (project_id,id,attempt_id,provider,reservation_id,"
        "source_namespace,provider_call_id,payload) VALUES ('p','usage','finished','openai',"
        "'reserved','fixture','old-call',CAST(:payload AS jsonb))",
        payload=payload.model_dump_json(),
    )
    _sql(conn, "UPDATE budget_fund SET held_tokens=100")
    return conn


def test_upgrade_preserves_stage_ledger_and_roundtrip(old):
    names = (
        "budget_fund",
        "reservation",
        "reservation_fund",
        "usage_record",
        "agent_snapshot",
        "request",
        "stage_run",
        "attempt",
    )
    before = schema_report(old)
    rows = {name: _rows(old, name) for name in names}
    migrate(old, "0019_ask_manager")
    assert {name: _rows(old, name) for name in names} == rows
    assert UsageRecord.model_validate(_rows(old, "usage_record")[0]["payload"]).tokens_total == 30
    command.downgrade(alembic_config(old), "0018_agent_registry")
    assert schema_report(old) == before
    assert {name: _rows(old, name) for name in names} == rows
    migrate(old, "0019_ask_manager")
    assert {name: _rows(old, name) for name in names} == rows


@pytest.fixture
def chat(old):
    migrate(old, "0019_ask_manager")
    _account(old)
    _seed(old)
    return old


def _seed(conn):
    _sql(
        conn,
        "INSERT INTO ask_conversation (id,actor_id,screen,title,expires_at) VALUES "
        "('chat','owner','manager','Demo',now()+interval '30 days')",
    )
    _sql(
        conn,
        "INSERT INTO ask_question "
        "(id,conversation_id,position,kind,language,text,state) VALUES "
        "('question','chat',1,'chat','vi','Demo','queued')",
    )
    _sql(conn, "INSERT INTO ask_question_project VALUES ('question','p')")
    _sql(
        conn,
        "INSERT INTO ask_source (question_id,kind,source_id,version,digest) VALUES "
        "('question','document','source','v1',:d)",
        d=VERSION,
    )
    _sql(
        conn,
        "INSERT INTO ask_report (id,question_id,kind,period_start,period_end) VALUES "
        "('report','question','day','2026-12-27','2026-12-28')",
    )
    _sql(
        conn,
        "INSERT INTO ask_report_schedule (id,actor_id,minute_of_day,timezone,language) "
        "VALUES ('schedule','owner',480,'Asia/Ho_Chi_Minh','vi')",
    )
    _sql(conn, "INSERT INTO ask_report_run VALUES ('schedule','2026-12-27','question')")
    _sql(
        conn,
        "INSERT INTO ask_call (id,question_id,actor_id,number,generation,account_id,pro"
        "vider,model,tier,send_state,deadline_at,status,reserved_tokens) VALUES ('call'"
        ",'question','owner',1,0,'account','openai','demo','cheap','prepared',now()+int"
        "erval '1 minute','held',100)",
    )
    _sql(conn, "INSERT INTO ask_call_project VALUES ('call','p')")
    _sql(conn, "INSERT INTO ask_call_fund (call_id,fund_id,held_tokens) VALUES ('call','g:old',100)")
    _sql(
        conn,
        "INSERT INTO ask_call_source (call_id,kind,source_id,version,digest) VALUES "
        "('call','document','source','v1',:d)",
        d=VERSION,
    )
    _sql(
        conn,
        "INSERT INTO ask_library "
        "(id,kind,source_id,part,version,digest,title,body,source_at) VALUES "
        "('entry','document','source',0,'v1',:d,'Demo','Demo',now())",
        d=VERSION,
    )


@pytest.mark.parametrize("scope,period", [("ask_day", "2026-12-27"), ("ask_question", None)])
def test_new_funds_and_downgrade_refuses_data(chat, scope, period):
    _sql(
        chat,
        "INSERT INTO budget_fund (id,scope,scope_key,period) VALUES ('g:ask',:s,'ask',:p)",
        s=scope,
        p=period,
    )
    with pytest.raises(IntegrityError) as error, chat.begin_nested():
        command.downgrade(alembic_config(chat), "0018_agent_registry")
    assert _constraint(error.value) == "ck_ask_manager_downgrade_funds"
    assert _sql(chat, "SELECT scope FROM budget_fund WHERE id='g:ask'").scalar_one() == scope
    assert _sql(chat, "SELECT count(*) FROM ask_question").scalar_one() == 1


def test_fund_order_includes_both_ask_scopes():
    expected = ("global_day", "project_day", "ask_day", "ask_question", "request", "task", "stage")
    funds = tuple(make_fund(s, None, s, None, 100) for s in reversed(expected))
    assert SCOPES == expected
    assert tuple(f.scope for f in ordered(funds)) == expected


CASES = [
    ("budget_fund", "scope='other',project_id='p',period=NULL,id='p:1:p:invalid'", "scope"),
    ("budget_fund", "scope='ask_day',project_id='p',id='p:1:p:invalid'", "project_scope"),
    ("budget_fund", "scope='ask_question',project_id='p',period=NULL,id='p:1:p:invalid'", "project_scope"),
    ("budget_fund", "scope='ask_day',period=NULL", "period_scope"),
    ("budget_fund", "scope='ask_question'", "period_scope"),
    ("ask_question", "generation=-1", "generation"),
    ("ask_question", "kind='other'", "kind"),
    ("ask_question", "language='other'", "language"),
    ("ask_question", "state='other'", "state"),
    ("ask_question", "state='running'", "lease"),
    ("ask_question", "worker_id='worker'", "lease"),
    ("ask_question", "lease_expires_at=now()", "lease"),
    ("ask_question", "state='running',worker_id='worker'", "lease"),
    ("ask_question", "state='running',lease_expires_at=now()", "lease"),
    ("ask_question", "state='cancelled'", "ended_at"),
    ("ask_question", "state='done',answer='{\"blocks\":[]}'", "ended_at"),
    ("ask_question", "state='failed',reason='provider_unknown'", "ended_at"),
    ("ask_question", "worker_id='w',lease_expires_at=now()", "lease"),
    ("ask_question", "ended_at=now()", "ended_at"),
    ("ask_question", "state='failed',ended_at=now()", "reason"),
    ("ask_question", "state='done',ended_at=now()", "answer_required"),
    ("ask_question", "answer='[]'", "answer"),
    ("ask_question", "answer='{}'", "answer"),
    ("ask_question", "answer='{\"blocks\":{}}'", "answer"),
    ("ask_question", "answer='{\"blocks\":[1]}'", "answer"),
    ("ask_report", "kind='other'", "kind"),
    ("ask_report", "kind='request'", "request_scope"),
    ("ask_report", "project_id='p',request_id='r'", "request_scope"),
    ("ask_report", "kind='request',request_id='r'", "request_scope"),
    ("ask_report", "period_end=period_start-1", "period"),
    ("ask_report_schedule", "minute_of_day=-1", "minute_of_day"),
    ("ask_report_schedule", "minute_of_day=1440", "minute_of_day"),
    ("ask_report_schedule", "language='other'", "language"),
    ("ask_report_schedule", "revision=0", "revision"),
    ("ask_call", "number=0", "number"),
    ("ask_call", "generation=-1", "generation"),
    ("ask_call", "tier='other'", "tier"),
    ("ask_call", "send_state='other',sent_at=now()", "send_state"),
    ("ask_call", "send_state='sent'", "sent_at"),
    ("ask_call", "send_state='answered'", "sent_at"),
    ("ask_call", "send_state='unknown'", "sent_at"),
    ("ask_call", "sent_at=now()", "sent_at"),
    ("ask_call", "status='other'", "status"),
    ("ask_call", "status='pending'", "pending_since"),
    ("ask_call", "status='settled'", "settled_at"),
    ("ask_call", "reserved_tokens=0", "reserved_tokens"),
    ("ask_call", "spent_tokens=-1", "spent_tokens"),
    ("ask_call_fund", "held_tokens=-1", "counters"),
    ("ask_call_fund", "spent_tokens=-1", "counters"),
    ("ask_library", "kind='lesson'", "kind"),
    ("ask_library", "part=-1", "part"),
]


@pytest.mark.parametrize("table,change,constraint", CASES)
def test_refuses_invalid_rows(chat, table, change, constraint):
    _reject(chat, f"UPDATE {table} SET {change}", f"ck_{table}_{constraint}")


def _copy(conn, table, **changes):
    _sql(
        conn,
        f"INSERT INTO {table} SELECT (jsonb_populate_record(NULL::{table},"
        f"to_jsonb(t)||CAST(:changes AS jsonb))).* FROM {table} t LIMIT 1",
        changes=json.dumps(changes),
    )


@pytest.mark.parametrize("table", ["ask_source", "ask_call_source", "ask_library"])
@pytest.mark.parametrize("project", [None, "p"])
def test_source_identity_counts_null_as_equal(chat, table, project):
    _sql(chat, f"UPDATE {table} SET project_id=:p", p=project)
    with pytest.raises(IntegrityError) as error, chat.begin_nested():
        _copy(chat, table, id="duplicate")
    assert _constraint(error.value).startswith(f"uq_{table}_")
    _copy(chat, table, id="versioned", version="v2")
    _copy(chat, table, id="scoped", project_id="q")
    assert _sql(chat, f"SELECT count(*) FROM {table}").scalar_one() == 3


@pytest.mark.parametrize("project", [None, "p"])
def test_schedule_unique_scope_and_defaults(chat, project):
    _sql(chat, "UPDATE ask_report_schedule SET project_id=:p", p=project)
    _reject(
        chat,
        "INSERT INTO ask_report_schedule "
        "(id,actor_id,project_id,minute_of_day,timezone,language) VALUES "
        "('other','owner',:p,0,'UTC','en')",
        "uq_ask_report_schedule_actor_id_project_id",
        p=project,
    )
    assert _sql(chat, "SELECT enabled,revision FROM ask_report_schedule").one() == (False, 1)


@pytest.mark.parametrize(
    "table,constraint",
    [
        ("ask_question", "uq_ask_question_conversation_id_position"),
        ("ask_report", "uq_ask_report_question_id"),
        ("ask_report_run", "pk_ask_report_run"),
        ("ask_question_project", "pk_ask_question_project"),
        ("ask_call_project", "pk_ask_call_project"),
        ("ask_call_fund", "pk_ask_call_fund"),
        ("ask_call", "uq_ask_call_question_id_number"),
    ],
)
def test_unique_relations(chat, table, constraint):
    with pytest.raises(IntegrityError) as error, chat.begin_nested():
        _copy(chat, table, id="other")
    assert _constraint(error.value) == constraint


@pytest.mark.parametrize(
    "table",
    ["ask_conversation", "ask_question", "ask_report", "ask_report_schedule", "ask_call", "ask_library"],
)
def test_primary_identity(chat, table):
    with pytest.raises(IntegrityError) as error, chat.begin_nested():
        _copy(chat, table)
    assert _constraint(error.value) == f"pk_{table}"


def test_provider_call_identity(chat):
    _sql(chat, "UPDATE ask_call SET provider_call_id='provider-call'")
    with pytest.raises(IntegrityError) as error, chat.begin_nested():
        _copy(chat, "ask_call", id="other", number=2)
    assert _constraint(error.value) == "uq_ask_call_provider_call_id"
    _copy(chat, "ask_call", id="other", number=2, provider_call_id=None)
    _copy(chat, "ask_call", id="third", number=3, provider="anthropic", provider_call_id="provider-call")
    _copy(chat, "ask_call", id="fourth", number=4, provider_call_id=None)
    assert _sql(chat, "SELECT count(*) FROM ask_call").scalar_one() == 4


def test_delete_chat_preserves_ledger_and_schedule_run(chat):
    names = ("ask_call", "ask_call_project", "ask_call_fund", "ask_call_source")
    before = {name: _rows(chat, name) for name in names}
    _sql(chat, "DELETE FROM ask_conversation WHERE id='chat'")
    for name in ("ask_question", "ask_question_project", "ask_source", "ask_report"):
        assert _rows(chat, name) == []
    assert {name: _rows(chat, name) for name in names} == before
    assert _sql(chat, "SELECT question_id FROM ask_report_run").all() == [(None,)]
    _reject(chat, "INSERT INTO ask_report_run VALUES ('schedule','2026-12-27',NULL)", "pk_ask_report_run")
    assert not {"text", "answer", "body"} & set(before["ask_call"][0])


def test_two_connections_only_one_running(engine, db):
    with engine.begin() as conn:
        _sql(conn, "INSERT INTO actor (id,kind,name) VALUES ('owner','owner','Owner')")
        _sql(conn, "INSERT INTO project (id,name) VALUES ('p','Demo'),('q','Other')")
        _sql(conn, "INSERT INTO budget_fund (id,scope,scope_key) VALUES ('g:old','ask_question','q')")
        _account(conn)
        _seed(conn)
        _sql(conn, "UPDATE ask_conversation SET project_id='p'")
        _sql(
            conn,
            "INSERT INTO ask_conversation (id,actor_id,project_id,screen,title,expires_at) "
            "VALUES ('second','owner','q','fleet','Demo',now()+interval '30 days')",
        )
        _sql(
            conn,
            "INSERT INTO ask_question "
            "(id,conversation_id,position,kind,language,text,state) VALUES "
            "('other','second',2,'chat','en','Demo','queued')",
        )
    results = _race(
        engine,
        [
            "UPDATE ask_question SET state='running',worker_id='worker',"
            f"lease_expires_at=now()+interval '1 minute' WHERE id='{key}'"
            for key in ("question", "other")
        ],
    )
    assert sorted(count for count, _ in results) == [0, 1]
    assert {name for _, name in results if name} == {"uq_ask_question_running"}
    with engine.connect() as conn:
        assert _sql(conn, "SELECT count(*) FROM ask_question WHERE state='running'").scalar_one() == 1


@pytest.mark.parametrize(
    "table,column",
    [
        ("ask_conversation", "actor_id"),
        ("ask_conversation", "project_id"),
        ("ask_question", "conversation_id"),
        ("ask_question_project", "question_id"),
        ("ask_question_project", "project_id"),
        ("ask_source", "question_id"),
        ("ask_source", "project_id"),
        ("ask_report", "question_id"),
        ("ask_report", "project_id"),
        ("ask_report_schedule", "actor_id"),
        ("ask_report_schedule", "project_id"),
        ("ask_report_run", "schedule_id"),
        ("ask_report_run", "question_id"),
        ("ask_call", "actor_id"),
        ("ask_call", "account_id"),
        ("ask_call_project", "call_id"),
        ("ask_call_project", "project_id"),
        ("ask_call_fund", "call_id"),
        ("ask_call_fund", "fund_id"),
        ("ask_call_source", "call_id"),
        ("ask_call_source", "project_id"),
        ("ask_library", "project_id"),
    ],
)
def test_refuses_missing_reference(chat, table, column):
    _reject(chat, f"UPDATE {table} SET {column}='missing'", f"fk_{table}_{column}")


def test_report_request_is_scoped(chat):
    _reject(
        chat,
        "UPDATE ask_report SET kind='request',project_id='q',request_id='r'",
        "fk_ask_report_project_id_request_id",
    )
    _sql(chat, "UPDATE ask_report SET kind='request',project_id='p',request_id='r'")
    assert _sql(chat, "SELECT request_id FROM ask_report").scalar_one() == "r"


def test_valid_question_and_call_states(chat):
    for state in ("running", "done", "failed", "cancelled", "queued"):
        _sql(
            chat,
            "UPDATE ask_question SET state=:s,worker_id=CASE WHEN :s='running' THEN 'w' END,"
            "lease_expires_at=CASE WHEN :s='running' THEN now() END,"
            "ended_at=CASE WHEN :s IN ('done','failed','cancelled') THEN now() END,"
            "reason=CASE WHEN :s='failed' THEN 'provider_unknown' END,"
            "answer=CASE WHEN :s='done' THEN '{\"blocks\":[{}]}'::jsonb END,reused_from='deleted'",
            s=state,
        )
        assert _sql(chat, "SELECT state FROM ask_question").scalar_one() == state
    for state in ("prepared", "sent", "answered", "unknown"):
        _sql(
            chat,
            "UPDATE ask_call SET send_state=:s,sent_at=CASE WHEN :s <> 'prepared' THEN now() END",
            s=state,
        )
        assert _sql(chat, "SELECT send_state FROM ask_call").scalar_one() == state
    for status in ("held", "pending", "settled"):
        _sql(
            chat,
            "UPDATE ask_call SET status=:s,pending_since=CASE WHEN :s='pending' THEN now() END,"
            "settled_at=CASE WHEN :s='settled' THEN now() END,spent_tokens=4294967296",
            s=status,
        )
        assert _sql(chat, "SELECT status,spent_tokens FROM ask_call").one() == (status, 2**32)


def test_library_has_no_knowledge_links(chat):
    assert (
        _sql(
            chat,
            "SELECT count(*) FROM pg_constraint WHERE contype='f' AND "
            "((conrelid='ask_library'::regclass AND confrelid::regclass::text LIKE 'knowledge_%') OR "
            "(confrelid='ask_library'::regclass AND conrelid::regclass::text LIKE 'knowledge_%'))",
        ).scalar_one()
        == 0
    )
