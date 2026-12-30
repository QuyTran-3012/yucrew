from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from time import monotonic

import pytest
from sqlalchemy import insert, select, text, update

from aegisflow.db import tables as t
from aegisflow.usage.funds import CallScope, FundsChanged, lock_funds
from aegisflow.usage.policy import BudgetPolicy
from aegisflow.usage.reserve import Refused, reserve, roll_over, settle
from tests.api.conftest import *  # noqa: F403
from tests.orchestration import conftest as orchestration
from tests.usage import NOW, assert_invariant
from tests.usage.test_reserve import record

run_seed = orchestration.run_seed

POLICY = BudgetPolicy(global_day_tokens=100_000, project_day_tokens=100_000)


@pytest.fixture(autouse=True)
def invariant(db):
    yield
    assert_invariant(db)


def race(engine, left, right):
    barrier = Barrier(2, timeout=5)

    def invoke(action):
        for retry in range(2):
            try:
                with engine.begin() as conn:
                    conn.execute(text("SET LOCAL statement_timeout = '10s'"))
                    if retry == 0:
                        barrier.wait()
                    return action(conn)
            except FundsChanged:
                if retry:
                    raise
        raise AssertionError("retry exhausted")

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.submit(invoke, left), pool.submit(invoke, right)
        return a.result(timeout=12), b.result(timeout=12)


def grant(conn, p, key, tokens, at=NOW):
    funds = lock_funds(conn, CallScope(project_id=p), defaults=POLICY, now=at)
    return reserve(conn, key, funds, tokens, project_id=p, now=at)


@pytest.mark.parametrize("two_projects", [False, True])
def test_70000_twice_100000_twenty_rounds(engine, make_project, two_projects):
    p = make_project("a")
    q = make_project("b") if two_projects else p
    began = monotonic()
    for round_ in range(20):
        at = NOW + timedelta(days=round_)
        a, b = race(
            engine,
            lambda c, n=round_, at=at: grant(c, p, f"a-{n}", 70_000, at),
            lambda c, n=round_, at=at: grant(c, q, f"b-{n}", 70_000, at),
        )
        assert sum(isinstance(x, Refused) for x in (a, b)) == 1
        with engine.connect() as conn:
            assert_invariant(conn)
    assert monotonic() - began < 30


def test_settle_a_against_reserve_b(engine, run_seed):
    p, r, run = run_seed()
    with engine.begin() as conn:
        conn.execute(
            insert(t.attempt).values(
                project_id=p, request_id=r, stage_run_id=run, id="attempt", generation=1, policy_epoch=0
            )
        )
        funds = lock_funds(conn, CallScope(project_id=p), defaults=POLICY, now=NOW)
        reserve(conn, "a", funds, 70_000, project_id=p, attempt_id="attempt", now=NOW)
    result, other = race(
        engine,
        lambda c: settle(c, p, "a", (record(input_total=20_000, output_total=0),), final=True, now=NOW),
        lambda c: grant(c, p, "b", 70_000),
    )
    assert result.spent == 20_000
    with engine.connect() as conn:
        global_fund = conn.execute(select(t.budget_fund).where(t.budget_fund.c.scope == "global_day")).one()
        assert global_fund.spent_tokens == 20_000
        assert global_fund.held_tokens == (0 if isinstance(other, Refused) else 70_000)


@pytest.mark.parametrize("against", ["reserve", "settle"])
def test_rollover_against_reserve_and_settle(engine, run_seed, against):
    p, r, run = run_seed()
    tomorrow = NOW + timedelta(days=1)
    with engine.begin() as conn:
        conn.execute(
            insert(t.attempt).values(
                project_id=p, request_id=r, stage_run_id=run, id="attempt", generation=1, policy_epoch=0
            )
        )
        funds = lock_funds(conn, CallScope(project_id=p), defaults=POLICY, now=NOW)
        reserve(conn, "a", funds, 70_000, project_id=p, attempt_id="attempt", now=NOW)

    def other(conn):
        if against == "reserve":
            return grant(conn, p, "b", 70_000, tomorrow)
        return settle(conn, p, "a", (record(input_total=20_000, output_total=0),), final=False, now=tomorrow)

    def rollover(conn):
        return roll_over(conn, p, "a", defaults=POLICY, now=tomorrow)

    result, competing = race(engine, rollover, other)
    if against == "settle":
        assert not isinstance(result, Refused)
    else:
        assert sum(isinstance(x, Refused) for x in (result, competing)) == 1
    with engine.connect() as conn:
        assert_invariant(conn)
        funds = conn.execute(select(t.budget_fund).where(t.budget_fund.c.scope == "global_day")).all()
        assert sum(f.spent_tokens for f in funds) == (20_000 if against == "settle" else 0)
        expected = 50_000 if against == "settle" else 140_000 if isinstance(result, Refused) else 70_000
        assert sum(f.held_tokens for f in funds) == expected


def test_membership_change_requires_transaction_retry(engine, run_seed):
    from sqlalchemy import event

    p, r, run = run_seed()
    tomorrow = NOW + timedelta(days=1)
    with engine.begin() as conn:
        conn.execute(
            insert(t.attempt).values(
                project_id=p, request_id=r, stage_run_id=run, id="attempt", generation=1, policy_epoch=0
            )
        )
        funds = lock_funds(conn, CallScope(project_id=p), defaults=POLICY, now=NOW)
        reserve(conn, "a", funds, 1000, project_id=p, attempt_id="attempt", now=NOW)
    barrier = Barrier(2, timeout=5)

    def settling():
        with engine.connect() as conn:
            first = True

            def pause(connection, cursor, statement, parameters, context, many):
                nonlocal first
                if first and statement.startswith("SELECT reservation_fund."):
                    first = False
                    barrier.wait()
                    barrier.wait()

            event.listen(conn, "after_cursor_execute", pause)
            with pytest.raises(FundsChanged), conn.begin():
                conn.execute(text("SET LOCAL statement_timeout = '10s'"))
                settle(conn, p, "a", (record(),), final=True, now=tomorrow)
            event.remove(conn, "after_cursor_execute", pause)

    def moving():
        barrier.wait()
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL statement_timeout = '10s'"))
            roll_over(conn, p, "a", defaults=POLICY, now=tomorrow)
        barrier.wait()

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.submit(settling), pool.submit(moving)
        a.result(timeout=12)
        b.result(timeout=12)
    with engine.begin() as conn:
        assert conn.scalar(select(t.usage_record.c.id)) is None
        result = settle(conn, p, "a", (record(),), final=True, now=tomorrow)
        assert result.spent == 116 and result.released == 884
        assert_invariant(conn)


def test_event_counter_is_locked_last(db, run_seed):
    from sqlalchemy import event

    from aegisflow.usage.reserve import extend, mark_unknown, resolve

    p, r, run = run_seed()
    db.execute(insert(t.actor).values(id="owner", kind="owner", name="Owner"))
    db.execute(
        insert(t.attempt).values(
            project_id=p, request_id=r, stage_run_id=run, id="attempt", generation=1, policy_epoch=0
        )
    )
    funds = lock_funds(db, CallScope(project_id=p), defaults=POLICY, now=NOW)
    statements = []

    def capture(connection, cursor, statement, parameters, context, many):
        statements.append(statement)

    event.listen(db, "before_cursor_execute", capture)
    try:
        operations = (
            lambda: reserve(db, "a", funds, 1000, project_id=p, attempt_id="attempt", now=NOW),
            lambda: settle(db, p, "a", (record(),), final=False, now=NOW),
            lambda: extend(db, p, "a", 150, now=NOW),
            lambda: mark_unknown(db, p, "a", now=NOW),
            lambda: resolve(db, p, "a", 116, actor_id="owner", now=NOW),
        )
        for operation in operations:
            statements.clear()
            operation()
            counters = [i for i, s in enumerate(statements) if s.startswith("UPDATE stream_counter ")]
            assert len(counters) == 1
            assert all(
                "FOR UPDATE" not in s
                and not s.startswith(
                    ("UPDATE budget_fund ", "UPDATE reservation ", "UPDATE reservation_fund ")
                )
                for s in statements[counters[0] + 1 :]
            )
    finally:
        event.remove(db, "before_cursor_execute", capture)


def test_reserve_replay_rechecks_membership_after_reservation_lock(db, make_project):
    from sqlalchemy import event

    p = make_project("replay")
    funds = lock_funds(db, CallScope(project_id=p), defaults=POLICY, now=NOW)
    first = reserve(db, "a", funds, 1000, project_id=p, now=NOW)
    statements = []

    def capture(connection, cursor, statement, parameters, context, many):
        statements.append(statement)

    event.listen(db, "before_cursor_execute", capture)
    try:
        assert reserve(db, "a", funds, 1000, project_id=p, now=NOW) == first
    finally:
        event.remove(db, "before_cursor_execute", capture)
    reads = [i for i, s in enumerate(statements) if s.startswith("SELECT reservation_fund.")]
    locks = [i for i, s in enumerate(statements) if "FOR UPDATE" in s]
    assert len(reads) == 2 and locks
    assert reads[0] < min(locks) <= max(locks) < reads[1]


commit_case = orchestration.commit_case
from tests.usage import test_worker_budget as worker_budget  # noqa: E402

model_case = worker_budget.model_case


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("claim", "cancel"),
        ("claim", "settle"),
        ("accept", "settle"),
        ("cancel", "settle"),
        ("accept", "cancel"),
    ],
)
def test_worker_and_ledger_two_requests_no_deadlock(engine, commit_case, model_case, left, right):
    from aegisflow.api.controls import _cancel_remaining
    from aegisflow.orchestration.claim import Lease, claim
    from aegisflow.orchestration.commit import accept
    from aegisflow.orchestration.policy import EnginePolicy
    from tests.orchestration.conftest import REGISTRY
    from tests.orchestration.test_commit import outputs

    began = monotonic()
    a = commit_case()
    prepared = outputs(a)
    p, r, run, _ = model_case(a.p)
    policy = EnginePolicy()
    with engine.begin() as conn:
        funds = lock_funds(
            conn,
            CallScope(
                project_id=p,
                request_id=a.r,
                call_key=a.lease.attempt_id,
                call_limit=a.stage.budget.max_tokens,
            ),
            defaults=BudgetPolicy(),
            now=a.at,
        )
        reserve(
            conn,
            a.lease.attempt_id,
            funds,
            a.stage.budget.max_tokens,
            project_id=p,
            attempt_id=a.lease.attempt_id,
            request_id=a.r,
            now=a.at,
        )
    b = None
    if left != "claim":
        with engine.begin() as conn:
            b = claim(conn, p, run.id, "worker", policy=policy)
        assert isinstance(b, Lease)

    def cancel(conn, request_id):
        row = conn.execute(
            select(t.request)
            .where(t.request.c.project_id == p, t.request.c.id == request_id)
            .with_for_update()
        ).one()
        _cancel_remaining(conn, row, a.at)
        conn.execute(
            update(t.request)
            .where(t.request.c.project_id == p, t.request.c.id == request_id)
            .values(status="cancelled", policy_epoch=row.policy_epoch + 1)
        )
        return "cancelled"

    def first(conn):
        if left == "claim":
            return claim(conn, p, run.id, "worker", policy=policy)
        if left == "accept":
            return accept(conn, a.lease, prepared, registry=REGISTRY, now=a.at)
        return cancel(conn, a.r)

    def second(conn):
        if right == "cancel":
            return cancel(conn, a.r if left == "claim" else r)
        target = a.lease if left == "claim" else b
        assert target is not None
        return settle(
            conn,
            p,
            target.attempt_id,
            (
                record(attempt_id=target.attempt_id).model_copy(
                    update={"adapter_call_key": target.attempt_id}
                ),
            ),
            final=True,
        )

    results = race(engine, first, second)
    if left == "claim":
        assert isinstance(results[0], Lease)
    if right == "settle":
        assert results[1].status == "settled" and results[1].spent == 116
    if right == "cancel":
        assert results[1] == "cancelled"
    with engine.connect() as conn:
        assert_invariant(conn)
        if left == "accept":
            assert conn.scalar(select(t.stage_run.c.status).where(t.stage_run.c.id == a.run)) == "succeeded"
        if left == "cancel":
            assert (
                conn.scalar(select(t.attempt.c.holds_write).where(t.attempt.c.id == a.lease.attempt_id))
                is False
            )
    assert monotonic() - began < 10
