from datetime import timedelta

import pytest
from pydantic import ValidationError
from sqlalchemy import insert, select, update

from aegisflow.contracts.usage import UsageConflict, UsageRecord
from aegisflow.db import tables as t
from aegisflow.usage.funds import CallScope, fund_id, lock_funds
from aegisflow.usage.policy import BudgetPolicy, day_of
from aegisflow.usage.reserve import (
    Refused,
    extend,
    mark_unknown,
    reserve,
    resolve,
    roll_over,
    settle,
)
from tests.api.conftest import *  # noqa: F403
from tests.orchestration import conftest as orchestration
from tests.usage import NOW, assert_invariant

run_seed = orchestration.run_seed

POLICY = BudgetPolicy(project_day_tokens=100_000, global_day_tokens=100_000)


@pytest.fixture(autouse=True)
def invariant(db):
    yield
    assert_invariant(db)


@pytest.fixture
def call(db, run_seed):
    p, r, run = run_seed()
    db.execute(insert(t.actor).values(id="owner", kind="owner", name="Owner"))
    db.execute(
        insert(t.attempt).values(
            project_id=p,
            request_id=r,
            stage_run_id=run,
            id="attempt",
            generation=1,
            policy_epoch=0,
        )
    )
    scope = CallScope(
        project_id=p, request_id=r, request_limit=100_000, call_key="attempt", call_limit=100_000
    )
    funds = lock_funds(db, scope, defaults=POLICY, now=NOW)

    def start(tokens=1000, key="call", **kw):
        return reserve(
            db, key, funds, tokens, project_id=p, request_id=r, attempt_id="attempt", now=NOW, **kw
        )

    return p, scope, funds, start


def record(key="receipt", **kw):
    return UsageRecord(
        provider="fake",
        adapter_namespace="test",
        adapter_call_key=key,
        input_total=kw.pop("input_total", 112),
        output_total=kw.pop("output_total", 4),
        **kw,
    )


def test_policy_and_day():
    assert BudgetPolicy().model_dump() == dict(
        project_day_tokens=2_000_000,
        global_day_tokens=4_000_000,
        timezone="Asia/Ho_Chi_Minh",
        alert_percent=80,
        pending_incident_hours=24,
    )
    assert day_of(POLICY, NOW - timedelta(hours=8)) == "2026-12-23"
    for kw in ({"timezone": "invalid"}, {"alert_percent": 101}, {"global_day_tokens": 0}, {"extra": 1}):
        with pytest.raises(ValidationError):
            BudgetPolicy.model_validate(kw)
    with pytest.raises(ValidationError):
        POLICY.alert_percent = 1


def test_fund_scope_order_limits_and_identity(db, call):
    p, scope, funds, _ = call
    assert [f.scope for f in funds] == ["global_day", "project_day", "request", "stage"]
    assert funds[-1].scope_key == "attempt"
    assert fund_id(None, "x") == "g:x"
    assert fund_id("ab:c", "x") == "p:4:ab:c:x"
    assert lock_funds(db, scope.model_copy(update={"request_limit": 1}), defaults=POLICY, now=NOW) == funds
    task = "task"
    db.execute(
        insert(t.task).values(
            project_id=p,
            request_id=scope.request_id,
            id=task,
            key="T",
            title="Task",
            status="queued",
            revision=1,
            token_estimate=1,
        )
    )
    scoped = lock_funds(db, scope.model_copy(update={"task_id": task}), defaults=POLICY, now=NOW)
    assert scoped[-2].scope == "task" and scoped[-2].limit_tokens is None
    unbounded = lock_funds(db, CallScope(project_id=p, request_id="other"), defaults=POLICY, now=NOW)
    assert unbounded[-1].limit_tokens is None


def test_1000_116_884_duplicate_and_metadata(db, call):
    p, _, _, start = call
    first = start()
    assert start() == first
    receipt = record(input_uncached=2, cache_read=100, cache_write=10)
    result = settle(db, p, "call", (receipt,), final=True, now=NOW)
    assert (result.spent, result.released, result.over, result.status) == (116, 884, 0, "settled")
    before = db.execute(select(t.budget_fund)).all()
    again = settle(db, p, "call", (receipt,), final=True, now=NOW)
    assert again.spent == 116 and again.released == 0
    assert db.execute(select(t.budget_fund)).all() == before
    assert len(db.execute(select(t.usage_record)).all()) == 1
    events = db.execute(select(t.event).order_by(t.event.c.stream_seq)).all()
    assert [e.type for e in events] == ["budget.reserved", "budget.settled"]
    assert all(set(e.payload) <= {"callId", "reserved", "spent", "released", "over"} for e in events)


def test_70000_20000_unknown_resolve_and_child(db, call):
    p, _, _, start = call
    start(70_000)
    partial = settle(db, p, "call", (record(input_total=20_000, output_total=None),), final=False, now=NOW)
    assert partial.spent == 20_000 and partial.status == "held"
    mark_unknown(db, p, "call", now=NOW)
    mark_unknown(db, p, "call", now=NOW + timedelta(hours=1))
    row = db.execute(select(t.reservation)).one()
    assert row.status == "pending" and row.pending_since == NOW
    assert {(f.spent_tokens, f.held_tokens) for f in db.execute(select(t.budget_fund))} == {(20_000, 50_000)}
    assert isinstance(start(40_000, "retry", parent_id="call"), Refused)
    child = start(1000, "child", parent_id="call")
    assert child.parent_id == "call"
    result = resolve(db, p, "call", None, actor_id="owner", now=NOW)
    assert result.spent == 70_000 and result.status == "settled"
    assert {(f.spent_tokens, f.held_tokens) for f in db.execute(select(t.budget_fund))} == {(70_000, 1000)}
    event = db.execute(select(t.event).where(t.event.c.type == "budget.resolved")).one()
    assert event.actor_id == "owner" and event.payload["spent"] == 70_000
    mark_unknown(db, p, "call", now=NOW)
    with pytest.raises(ValueError):
        resolve(db, p, "call", 1, actor_id="owner", now=NOW)


def test_extend_600_850_needs_150(db, call):
    p, _, _, start = call
    start()
    settle(db, p, "call", (record("a", input_total=600, output_total=0),), final=False, now=NOW)
    settle(db, p, "call", (record("b", input_total=250, output_total=0),), final=False, now=NOW)
    result = extend(db, p, "call", 150, now=NOW)
    assert not isinstance(result, Refused)
    assert result.reserved_tokens == 1150
    assert {f.held_tokens for f in db.execute(select(t.budget_fund))} == {300}
    before = db.execute(select(t.budget_fund)).all()
    assert isinstance(extend(db, p, "call", 100_000, now=NOW), Refused)
    assert db.execute(select(t.budget_fund)).all() == before


def test_over_1120_blocks_next_and_no_writes_on_refusal(db, call):
    p, _, funds, start = call
    db.execute(update(t.budget_fund).values(limit_tokens=1000))
    start()
    result = settle(db, p, "call", (record(input_total=1120, output_total=0),), final=True, now=NOW)
    assert result.spent == 1120 and result.over == 120
    before = db.execute(select(t.reservation)).all(), db.execute(select(t.budget_fund)).all()
    refused = reserve(db, "next", funds, 1, project_id=p, now=NOW)
    assert refused == Refused(scope="global_day", available=-120)
    assert before == (db.execute(select(t.reservation)).all(), db.execute(select(t.budget_fund)).all())


@pytest.mark.parametrize("receipts", [(), (record(output_total=None),)])
def test_final_missing_stays_pending(db, call, receipts):
    p, _, _, start = call
    start()
    result = settle(db, p, "call", receipts, final=True, now=NOW)
    assert result.status == "pending" and result.released == 0
    assert {f.held_tokens for f in db.execute(select(t.budget_fund))} == {1000 - result.spent}


def test_conflict_before_any_write_late_receipt_review_and_cancel(db, call):
    p, scope, _, start = call
    start()
    receipt = record()
    settle(db, p, "call", (receipt,), final=True, now=NOW)
    before = db.execute(select(t.usage_record)).all(), db.execute(select(t.event)).all()
    with pytest.raises(UsageConflict):
        settle(db, p, "call", (record("new"), record(input_total=113)), final=True, now=NOW)
    assert before == (db.execute(select(t.usage_record)).all(), db.execute(select(t.event)).all())
    db.execute(update(t.request).where(t.request.c.id == scope.request_id).values(status="cancelled"))
    funds = db.execute(select(t.budget_fund)).all()
    settle(db, p, "call", (record("late"),), final=True, now=NOW)
    assert db.execute(select(t.budget_fund)).all() == funds
    assert (
        db.scalar(select(t.event.c.type).order_by(t.event.c.stream_seq.desc()).limit(1))
        == "usage.needs_review"
    )
    assert len(db.execute(select(t.usage_record)).all()) == 2


def test_rollover_spent_stays_and_correction_newest_first(db, call):
    p, _, _, start = call
    start()
    settle(db, p, "call", (record(input_total=600, output_total=0),), final=False, now=NOW)
    tomorrow = NOW + timedelta(days=1)
    roll_over(db, p, "call", defaults=POLICY, now=tomorrow)
    before = db.execute(select(t.budget_fund)).all()
    roll_over(db, p, "call", defaults=POLICY, now=tomorrow)
    assert db.execute(select(t.budget_fund)).all() == before
    days = db.execute(
        select(t.budget_fund).where(t.budget_fund.c.scope == "global_day").order_by(t.budget_fund.c.period)
    ).all()
    assert [(f.spent_tokens, f.held_tokens) for f in days] == [(600, 0), (0, 400)]
    settle(db, p, "call", (record("more", input_total=250, output_total=0),), final=False, now=tomorrow)
    mark_unknown(db, p, "call", now=tomorrow)
    result = resolve(db, p, "call", 500, actor_id="owner", now=tomorrow)
    assert result.spent == 500 and result.released == 150
    days = db.execute(
        select(t.budget_fund).where(t.budget_fund.c.scope == "global_day").order_by(t.budget_fund.c.period)
    ).all()
    assert [(f.spent_tokens, f.held_tokens) for f in days] == [(500, 0), (0, 0)]


def test_rollover_refused_atomic_and_project_isolation(db, call):
    p, _, _, start = call
    start()
    tomorrow = NOW + timedelta(days=1)
    new = lock_funds(db, CallScope(project_id=p), defaults=POLICY, now=tomorrow)
    reserve(db, "other", new, 99_500, project_id=p, now=tomorrow)
    before = db.execute(select(t.reservation_fund)).all(), db.execute(select(t.budget_fund)).all()
    assert isinstance(roll_over(db, p, "call", defaults=POLICY, now=tomorrow), Refused)
    assert before == (db.execute(select(t.reservation_fund)).all(), db.execute(select(t.budget_fund)).all())
    for project, key in (("missing", "call"), (p, "missing")):
        with pytest.raises(LookupError, match="^reservation not found$"):
            mark_unknown(db, project, key, now=NOW)


def test_partial_breakdown_books_known_tokens(db, call):
    p, _, _, start = call
    start()
    result = settle(
        db,
        p,
        "call",
        (record(input_total=None, output_total=None, input_uncached=2, cache_read=100, reasoning_output=4),),
        final=True,
        now=NOW,
    )
    assert (result.spent, result.status) == (106, "pending")
    assert {f.held_tokens for f in db.execute(select(t.budget_fund))} == {894}


def test_provider_identity_dedupe_and_adapter_alias_conflict_before_write(db, call):
    p, _, _, start = call
    start()
    receipt = record(source_namespace="source", provider_call_id="provider-call")
    settle(db, p, "call", (receipt, receipt), final=False, now=NOW)
    assert len(db.execute(select(t.usage_record)).all()) == 1
    before = db.execute(select(t.usage_record)).all(), db.execute(select(t.event)).all()
    with pytest.raises(UsageConflict, match="^usage conflict$"):
        settle(
            db,
            p,
            "call",
            (
                record("another", source_namespace="source", provider_call_id="different", input_total=1),
                record(
                    "another", source_namespace="source", provider_call_id="different-again", input_total=2
                ),
            ),
            final=True,
            now=NOW,
        )
    assert before == (db.execute(select(t.usage_record)).all(), db.execute(select(t.event)).all())


def test_receipt_cannot_be_reused_by_another_call(db, call):
    p, _, _, start = call
    start()
    start(1000, "child", parent_id="call")
    settle(db, p, "call", (record(),), final=True, now=NOW)
    before = db.execute(select(t.budget_fund)).all()
    with pytest.raises(UsageConflict, match="^usage conflict$"):
        settle(db, p, "child", (record(),), final=True, now=NOW)
    assert db.execute(select(t.budget_fund)).all() == before
