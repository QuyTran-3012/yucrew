from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from time import monotonic

import pytest
from sqlalchemy import insert, select, text

from aegisflow.db import tables as t
from aegisflow.usage.funds import CallScope, lock_funds
from aegisflow.usage.policy_rows import POLICY_LOCK, active_policy
from aegisflow.usage.reserve import reserve, roll_over
from tests.api.conftest import *  # noqa: F403
from tests.usage import NOW
from tests.usage.test_policy_rows import DEFAULTS, change


@pytest.mark.parametrize("midnight", [False, True])
def test_waiting_claim_creates_day_with_replaced_limit(engine, db, make_project, midnight):
    p = make_project("waiting-policy")
    db.execute(insert(t.actor).values(id="owner", kind="owner", name="Owner"))
    db.commit()
    instant = NOW.replace(hour=16, minute=59, second=59)
    scope = CallScope(project_id=p)
    with engine.begin() as conn:
        lock_funds(conn, scope, defaults=DEFAULTS, now=instant - timedelta(days=1))
    start = Barrier(2, timeout=10)
    waiter = []
    observed = []

    def writer():
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '8s'"))
            change(conn, p, tokens=300, at=instant)
            start.wait()
            deadline = monotonic() + 8
            while monotonic() < deadline:
                waiting = conn.scalar(
                    text(
                        "SELECT EXISTS (SELECT FROM pg_locks WHERE pid = :pid "
                        "AND locktype = 'advisory' AND objid = :key AND NOT granted)"
                    ),
                    {"pid": waiter[0], "key": POLICY_LOCK},
                )
                if waiting:
                    observed.append(True)
                    break
            assert observed == [True]

    def claimant():
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '8s'"))
            waiter.append(conn.scalar(text("SELECT pg_backend_pid()")))
            start.wait()
            funds = lock_funds(conn, scope, defaults=DEFAULTS, now=instant + timedelta(seconds=int(midnight)))
            assert next(f for f in funds if f.scope == "project_day").limit_tokens == 300
            reserve(conn, "waiting", funds, 250, project_id=p, now=instant)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = (pool.submit(writer), pool.submit(claimant))
        for future in futures:
            future.result(timeout=15)
    with engine.connect() as conn:
        days = conn.execute(
            select(t.budget_fund).where(t.budget_fund.c.project_id == p).order_by(t.budget_fund.c.period)
        ).all()
        assert days[0].limit_tokens == 100
        assert days[0].held_tokens == 0
        assert [r.limit_tokens for r in days[1:]] == ([300, 300] if midnight else [300])
        assert days[-1].held_tokens == 250


def test_rollover_reads_replaced_policy(engine, db, make_project):
    p = make_project("rollover-policy")
    db.execute(insert(t.actor).values(id="owner", kind="owner", name="Owner"))
    db.commit()
    with engine.begin() as conn:
        funds = lock_funds(conn, CallScope(project_id=p), defaults=DEFAULTS, now=NOW)
        reserve(conn, "rolling", funds, 60, project_id=p, defaults=DEFAULTS, now=NOW)
    with engine.begin() as conn:
        change(conn, p, tokens=300, percent=20)
    with engine.begin() as conn:
        roll_over(conn, p, "rolling", defaults=DEFAULTS, now=NOW + timedelta(days=1))
        policy = active_policy(conn, DEFAULTS, p)
        rows = conn.execute(
            select(t.budget_fund).where(t.budget_fund.c.project_id == p).order_by(t.budget_fund.c.period)
        ).all()
        assert [r.limit_tokens for r in rows] == [policy.project_day_tokens] * 2
        assert [r.held_tokens for r in rows] == [0, 60]
        alerts = conn.execute(select(t.event).where(t.event.c.type == "budget.alert")).all()
        assert [row.payload["percent"] for row in alerts] == [20, 20]
