from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import delete, insert, select, update

from aegisflow.ask_manager import ledger as l
from aegisflow.ask_manager.sources import Source
from aegisflow.contracts.usage import UsageConflict, UsageRecord
from aegisflow.db import tables as t
from aegisflow.usage.funds import CallScope, Refused, day_fund, lock_funds, lock_rows
from aegisflow.usage.policy import BudgetPolicy, day_of
from aegisflow.usage.reserve import reserve
from tests.usage import NOW
from tests.usage.test_lock_order import race

POLICY = BudgetPolicy(global_day_tokens=100_000, project_day_tokens=100_000)


@pytest.fixture
def chat(engine, owner):
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_account).values(
                id="account", provider="openai", label="Fake", status="active", kind="api_key"
            )
        )

    def start(conn, key="call", **kw):
        arguments: dict[str, Any] = dict(
            call_id=key,
            question_id="question",
            actor_id=owner,
            number=1,
            generation=1,
            account_id="account",
            provider="openai",
            model="fake",
            tier="cheap",
            tokens=1000,
            seconds=60,
            project_ids=(),
            sources=(),
            defaults=POLICY,
            now=NOW,
        )
        return l.hold(conn, **(arguments | kw))

    return start


def receipt(**kw):
    return UsageRecord.model_validate(
        dict(
            provider="openai",
            adapter_namespace="ask",
            adapter_call_key="call",
            input_total=100,
            output_total=16,
        )
        | kw
    )


def balances(conn):
    return conn.execute(select(t.budget_fund).order_by(t.budget_fund.c.id)).all()


def test_three_projects_count_once_sources_and_idempotency(db, chat, make_project):
    projects = tuple(make_project(str(i)) for i in range(3))
    sources = tuple(Source(kind="project_figures", project_id=p, source_id=p) for p in projects)
    first = chat(db, project_ids=projects + projects, sources=sources + sources)
    assert chat(db, tokens=2000) == first
    funds = balances(db)
    assert len(funds) == 6 and {f.held_tokens for f in funds} == {1000}
    assert len(db.execute(select(t.ask_call_source)).all()) == 3
    assert len(db.execute(select(t.ask_call_project)).all()) == 3
    assert l.sent(db, "call", 1, now=NOW)
    result = l.settle(db, "call", receipt(), now=NOW)
    assert (result.spent, result.released, result.over, result.status) == (116, 884, 0, "settled")
    before = balances(db)
    assert {(f.spent_tokens, f.held_tokens) for f in before} == {(116, 0)}
    assert l.settle(db, "call", receipt(), now=NOW).released == 0
    assert chat(db).status == "settled"
    assert balances(db) == before
    with pytest.raises(UsageConflict, match="^usage conflict$"):
        l.settle(db, "call", receipt(input_total=101), now=NOW)
    assert balances(db) == before
    with pytest.raises(ValueError, match="call number conflict"):
        chat(db, "other")


@pytest.mark.parametrize("scope", ["global_day", "project_day", "ask_day", "ask_question"])
def test_refusal_changes_nothing(db, chat, make_project, scope):
    p = make_project("project")
    chat(db, project_ids=(p,))
    db.execute(update(t.budget_fund).where(t.budget_fund.c.scope == scope).values(limit_tokens=1000))
    before = balances(db)
    result = chat(db, "next", number=2, project_ids=(p,))
    assert result == Refused(scope=scope, available=0)
    assert balances(db) == before
    assert len(db.execute(select(t.ask_call)).all()) == 1


def test_initial_refusal_and_seventh_call(db, chat):
    assert chat(db, tokens=20_001).scope == "ask_question"
    assert balances(db) == []
    for i in range(1, 7):
        chat(db, str(i), number=i)
        l.release(db, str(i), now=NOW)
    before = balances(db)
    assert chat(db, "seventh", number=7).scope == "calls"
    assert balances(db) == before
    assert len(db.execute(select(t.ask_call)).all()) == 6


@pytest.mark.parametrize("offset,refused", [(40, False), (50, True), (61, False)])
def test_policy_midnight(db, chat, offset, refused):
    at = NOW.replace(hour=16, minute=59) + timedelta(seconds=offset)
    result = chat(db, now=at)
    if refused:
        assert result.scope == "day_end" and balances(db) == []
    else:
        assert result.deadline_at == min(
            at + timedelta(seconds=60), NOW.replace(hour=17) + timedelta(days=int(offset > 60))
        )
        assert {f.period for f in balances(db) if f.scope != "ask_question"} == {day_of(POLICY, at)}
        l.sent(db, "call", 1, now=at)
        l.mark_unknown(db, "call", now=at)
        before = balances(db)
        assert chat(db, now=at + timedelta(days=1)).id == "call"
        assert balances(db) == before


def test_send_generation_deadline_and_release(db, chat):
    held = chat(db)
    assert not l.sent(db, "call", 0, now=NOW)
    assert not l.sent(db, "call", 1, now=held.deadline_at)
    assert l.sent(db, "call", 1, now=NOW)
    assert not l.sent(db, "call", 1, now=NOW)
    with pytest.raises(ValueError):
        l.release(db, "call", now=NOW)
    assert {f.held_tokens for f in balances(db)} == {1000}
    chat(db, "prepared", number=2)
    l.release(db, "prepared", now=NOW)
    l.release(db, "prepared", now=NOW)
    assert {f.held_tokens for f in balances(db)} == {1000}


@pytest.mark.parametrize(
    "record,known",
    [
        (None, 0),
        (
            receipt(
                input_total=None, output_total=None, input_uncached=2, cache_read=100, reasoning_output=4
            ),
            106,
        ),
    ],
)
def test_missing_pending_unknown_resolve_audited_once(db, chat, owner, record, known):
    chat(db)
    l.sent(db, "call", 1, now=NOW)
    result = l.settle(db, "call", record, now=NOW)
    assert result.status == "pending" and result.spent == known and result.released == 0
    assert {(f.spent_tokens, f.held_tokens) for f in balances(db)} == {(known, 1000 - known)}
    l.mark_unknown(db, "call", now=NOW)
    l.mark_unknown(db, "call", now=NOW + timedelta(hours=1))
    assert db.execute(select(t.ask_call.c.pending_since)).scalar_one() == NOW
    result = l.resolve(db, "call", None, actor_id=owner, now=NOW)
    assert result.spent == 1000 and result.status == "settled"
    with pytest.raises(ValueError):
        l.resolve(db, "call", None, actor_id=owner, now=NOW)
    audits = db.execute(select(t.audit_log).where(t.audit_log.c.action == "ask.budget_resolved")).all()
    assert len(audits) == 1 and audits[0].detail == {
        "callId": "call",
        "spent": 1000,
        "released": 0,
        "over": 0,
    }


def test_unknown_actual_correction_and_overage(db, chat, owner):
    chat(db)
    l.sent(db, "call", 1, now=NOW)
    l.mark_unknown(db, "call", now=NOW)
    assert db.execute(select(t.ask_call.c.send_state)).scalar_one() == "unknown"
    result = l.resolve(db, "call", 116, actor_id=owner, now=NOW)
    assert result.spent == 116 and result.released == 884
    chat(db, "over", number=2)
    l.sent(db, "over", 1, now=NOW)
    result = l.settle(db, "over", receipt(input_total=1120, output_total=0), now=NOW)
    assert (result.spent, result.over) == (1120, 120)
    assert {(f.spent_tokens, f.held_tokens) for f in balances(db)} == {(1236, 0)}


def test_deleting_conversation_preserves_ledger(db, chat, owner):
    db.execute(
        insert(t.ask_conversation).values(
            id="conversation",
            actor_id=owner,
            screen="manager",
            title="Fake",
            expires_at=NOW + timedelta(days=30),
        )
    )
    db.execute(
        insert(t.ask_question).values(
            id="question",
            conversation_id="conversation",
            position=1,
            kind="chat",
            language="en",
            text="Fake",
            state="queued",
        )
    )
    chat(db)
    db.execute(delete(t.ask_conversation))
    assert db.execute(select(t.ask_question)).first() is None
    assert db.execute(select(t.ask_call)).one().question_id == "question"
    assert len(db.execute(select(t.ask_call_fund)).all()) == 3


@pytest.mark.parametrize("scope", ["global_day", "project_day", "ask_day"])
def test_last_tokens_real_race(engine, chat, make_project, scope):
    p = make_project("project")
    policy = POLICY.model_copy(update={scope + "_tokens": 1000}) if scope != "ask_day" else POLICY

    def ask(conn, key="chat", **kw):
        return chat(conn, key, project_ids=(p,), defaults=policy, limits=l.Limits(day_tokens=1000), **kw)

    def other(conn):
        if scope == "ask_day":
            return ask(conn, "other", question_id="other")
        funds = lock_funds(conn, CallScope(project_id=p), defaults=policy, now=NOW)
        return reserve(conn, "stage", funds, 1000, project_id=p, now=NOW)

    results = race(engine, ask, other)
    assert sum(isinstance(r, Refused) for r in results) == 1
    with engine.connect() as conn:
        funds = balances(conn)
        assert all(f.held_tokens == 1000 for f in funds)


def test_full_chat_day_does_not_stop_stage(db, chat, make_project):
    p = make_project("project")
    chat(db, limits=l.Limits(day_tokens=1000))
    assert chat(db, "no", number=2).scope == "ask_day"
    funds = lock_funds(db, CallScope(project_id=p), defaults=POLICY, now=NOW)
    result = reserve(db, "stage", funds, 1000, project_id=p, now=NOW)
    assert not isinstance(result, Refused)
    assert result.status == "held"


def test_stage_chat_two_projects_no_deadlock_thirty_rounds(engine, chat, make_project):
    projects = tuple(sorted(make_project(str(i)) for i in range(2)))
    for i in range(30):
        at = NOW + timedelta(days=i)

        def stage(conn, i=i, at=at):
            funds = lock_rows(
                conn,
                (
                    day_fund(None, day_of(POLICY, at), POLICY),
                    *(day_fund(p, day_of(POLICY, at), POLICY) for p in projects),
                ),
                create=True,
            )
            # Hai project dùng cùng quỹ chung, như hai khoản giữ stage trong một giao dịch.
            return tuple(
                reserve(
                    conn,
                    f"stage-{i}-{p}",
                    tuple(f for f in funds if f.project_id in (None, p)),
                    100,
                    project_id=p,
                    now=at,
                )
                for p in projects
            )

        results = race(
            engine,
            stage,
            lambda c, i=i, at=at: chat(
                c, f"chat-{i}", question_id=f"q-{i}", project_ids=projects[::-1], now=at
            ),
        )
        assert all(r.status == "held" for r in results[0])
        assert results[1].status == "held"


def test_pending_receipt_can_be_completed_without_second_booking(db, chat):
    chat(db)
    l.sent(db, "call", 1, now=NOW)
    partial = receipt(output_total=None)
    l.settle(db, "call", partial, now=NOW)
    before = balances(db)
    l.settle(db, "call", partial, now=NOW)
    assert balances(db) == before
    result = l.settle(db, "call", receipt(), now=NOW)
    assert result.spent == 116 and result.released == 884
    assert {(f.spent_tokens, f.held_tokens) for f in balances(db)} == {(116, 0)}


def test_unknown_hold_stays_on_old_day_new_call_uses_new_funds(db, chat):
    at = NOW.replace(hour=16, minute=59, second=40)
    chat(db, now=at)
    l.sent(db, "call", 1, now=at)
    l.mark_unknown(db, "call", now=at)
    tomorrow = at + timedelta(seconds=21)
    chat(db, "next", number=2, now=tomorrow)
    days = db.execute(
        select(t.budget_fund).where(t.budget_fund.c.scope == "global_day").order_by(t.budget_fund.c.period)
    ).all()
    assert [(f.period, f.held_tokens) for f in days] == [("2026-12-24", 1000), ("2026-12-25", 1000)]
    l.settle(db, "call", receipt(), now=tomorrow)
    days = db.execute(
        select(t.budget_fund).where(t.budget_fund.c.scope == "global_day").order_by(t.budget_fund.c.period)
    ).all()
    assert [(f.spent_tokens, f.held_tokens) for f in days] == [(116, 0), (0, 1000)]


def test_active_project_policies_and_alerts(db, chat, make_project, owner):
    projects = tuple(make_project(str(i)) for i in range(3))
    for p, percent in zip(projects, (20, 30, 40), strict=True):
        db.execute(
            insert(t.budget_policy).values(
                project_id=p,
                revision=1,
                day_tokens=2000,
                alert_percent=percent,
                reason="Fake",
                actor_id=owner,
            )
        )
    chat(db, project_ids=projects)
    assert sorted(
        e.payload["percent"] for e in db.execute(select(t.event).where(t.event.c.type == "budget.alert"))
    ) == [20, 30, 40]
    l.sent(db, "call", 1, now=NOW)
    l.settle(db, "call", receipt(), now=NOW)
    assert all(f.alerted_at is None for f in balances(db))


def test_pending_receipt_refuses_the_receipt_of_another_call(db, chat):
    chat(db)
    l.sent(db, "call", 1, now=NOW)
    l.settle(db, "call", receipt(output_total=None), now=NOW)
    before = balances(db)
    with pytest.raises(UsageConflict):
        l.settle(db, "call", receipt(adapter_call_key="other"), now=NOW)
    assert balances(db) == before


def test_daily_funds_use_owner_timezone_under_policy_lock(db, chat):
    from datetime import UTC, datetime

    db.execute(
        insert(t.safe_setting).values(
            key="timezone", value="Pacific/Kiritimati", revision=1, changed_by="owner"
        )
    )
    at = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    result = chat(db, now=at)
    assert result.status == "held"
    periods = {row.period for row in balances(db) if row.period is not None}
    assert periods == {"2026-01-02"}
