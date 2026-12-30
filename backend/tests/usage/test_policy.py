from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from sqlalchemy import select, update

from aegisflow.db import tables as t
from aegisflow.usage.funds import CallScope, lock_funds
from aegisflow.usage.policy import BudgetPolicy
from aegisflow.usage.reserve import extend, reserve, settle
from tests.api.conftest import *  # noqa: F403
from tests.orchestration import conftest as orchestration
from tests.usage import NOW, test_reserve

call = test_reserve.call
record = test_reserve.record
run_seed = orchestration.run_seed


def alerts(conn):
    return conn.execute(select(t.event).where(t.event.c.type == "budget.alert")).all()


def test_alert_once_clear_and_realert(db, call):
    project, _, _, start = call
    start(80_000)
    extend(db, project, "call", 1, now=NOW)
    events = alerts(db)
    assert len(events) == 2
    assert {e.payload["scope"] for e in events} == {"project_day", "request"}
    assert all(set(e.payload) == {"scope", "percent", "requestId"} for e in events)
    assert {e.payload["percent"] for e in events} == {80}
    settle(db, project, "call", (record(input_total=1, output_total=0),), final=True, now=NOW)
    assert all(f.alerted_at is None for f in db.execute(select(t.budget_fund)))
    start(80_000, "second", parent_id="call")
    assert len(alerts(db)) == 4
    db.execute(update(t.budget_fund).where(t.budget_fund.c.scope == "request").values(limit_tokens=200_000))
    extend(db, project, "second", 1, now=NOW)
    assert db.scalar(select(t.budget_fund.c.alerted_at).where(t.budget_fund.c.scope == "request")) is None


def test_unlimited_request_never_alerts(db, call):
    project, _, funds, _ = call
    db.execute(update(t.budget_fund).where(t.budget_fund.c.scope == "request").values(limit_tokens=None))
    reserve(db, "unlimited", funds, 80_000, project_id=project, now=NOW)
    assert [e.payload["scope"] for e in alerts(db)] == ["project_day"]


def test_concurrent_crossing_alerts_once(engine, run_seed):
    project, request, _ = run_seed()
    policy = BudgetPolicy(project_day_tokens=100, global_day_tokens=1000)
    scope = CallScope(project_id=project, request_id=request, request_limit=100)
    with engine.begin() as conn:
        lock_funds(conn, scope, defaults=policy, now=NOW)
    barrier = Barrier(2, timeout=10)

    def run(i):
        with engine.begin() as conn:
            barrier.wait()
            funds = lock_funds(conn, scope, defaults=policy, now=NOW)
            reserve(conn, str(i), funds, 40, project_id=project, request_id=request, now=NOW)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(run, range(2)))
    with engine.connect() as conn:
        assert len(alerts(conn)) == 2


def test_extend_rollover_and_resolve_update_alerts(db, call):
    from datetime import timedelta

    from aegisflow.usage.reserve import mark_unknown, resolve, roll_over

    project, _, _, start = call
    start(500)
    extend(db, project, "call", 500, now=NOW, alert_percent=1)
    assert len(alerts(db)) == 2
    tomorrow = NOW + timedelta(days=1)
    roll_over(db, project, "call", defaults=test_reserve.POLICY, now=tomorrow, alert_percent=1)
    assert len(alerts(db)) == 3
    mark_unknown(db, project, "call", now=tomorrow)
    resolve(db, project, "call", 0, actor_id="owner", now=tomorrow, alert_percent=1)
    assert all(row.alerted_at is None for row in db.execute(select(t.budget_fund)))
