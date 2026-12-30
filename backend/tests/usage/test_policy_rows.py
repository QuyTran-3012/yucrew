from datetime import timedelta

import pytest
from sqlalchemy import delete, insert, select, update
from sqlalchemy.exc import DBAPIError

from aegisflow.db import tables as t
from aegisflow.usage.funds import CallScope, Refused, lock_funds
from aegisflow.usage.policy import BudgetPolicy
from aegisflow.usage.policy_rows import PolicyConflict, active_policy, change_limit
from aegisflow.usage.reserve import mark_unknown, reserve, resolve, settle
from tests.api.conftest import *  # noqa: F403
from tests.usage import NOW, test_reserve

call = test_reserve.call
record = test_reserve.record
run_seed = test_reserve.run_seed

DEFAULTS = BudgetPolicy(project_day_tokens=100, global_day_tokens=1000, alert_percent=70)


def change(conn, project, revision=0, tokens=200, percent=50, at=NOW):
    return change_limit(
        conn,
        DEFAULTS,
        project_id=project,
        day_tokens=tokens,
        alert_percent=percent,
        reason="Thay trần kiểm thử",
        expected_revision=revision,
        actor_id="owner",
        now=at,
    )


def test_precedence_and_revisions(db, make_project):
    p, other = make_project("policy"), make_project("other")
    db.execute(insert(t.actor).values(id="owner", kind="owner", name="Owner"))
    assert active_policy(db, DEFAULTS, p) == DEFAULTS
    change(db, p, tokens=123, percent=43)
    assert active_policy(db, DEFAULTS, p).project_day_tokens == 123
    assert active_policy(db, DEFAULTS, other) == DEFAULTS
    change(db, None, tokens=999, percent=61)
    assert active_policy(db, DEFAULTS, other) == DEFAULTS.model_copy(
        update={"global_day_tokens": 999, "alert_percent": 61}
    )
    policy = active_policy(db, DEFAULTS, p)
    assert (policy.project_day_tokens, policy.global_day_tokens, policy.alert_percent) == (123, 999, 43)
    change(db, p, revision=1, tokens=456)
    assert active_policy(db, DEFAULTS, p).project_day_tokens == 456
    with pytest.raises(PolicyConflict):
        change(db, p)
    assert policy.timezone == DEFAULTS.timezone
    assert policy.pending_incident_hours == DEFAULTS.pending_incident_hours
    assert db.scalar(select(t.audit_log.c.action)) == "budget.policy_changed"
    assert all("reason" not in e.payload for e in db.execute(select(t.event)))


def test_lower_pending_and_settlement(db, call):
    p, _, _, start = call
    start(1000)
    mark_unknown(db, p, "call", now=NOW)
    result = change(db, p, tokens=500)
    assert (result.before, result.after, result.spent, result.held) == (100_000, 500, 0, 1000)
    funds = lock_funds(db, CallScope(project_id=p), defaults=DEFAULTS, now=NOW)
    refused = reserve(db, "next", funds, 1, project_id=p, now=NOW)
    assert isinstance(refused, Refused) and refused.scope == "project_day"
    assert db.scalar(select(t.reservation.c.status)) == "pending"
    resolve(db, p, "call", 800, actor_id="owner", now=NOW)
    assert (
        db.scalar(select(t.budget_fund.c.spent_tokens).where(t.budget_fund.c.scope == "project_day")) == 800
    )


def test_running_call_settles_after_lower(db, call):
    p, _, _, start = call
    start(1000)
    change(db, p, tokens=500)
    result = settle(db, p, "call", (record(input_total=900, output_total=0),), final=True, now=NOW)
    assert result.spent == 900 and result.status == "settled"


def test_midnight_and_insert_only(db, call):
    p, _, _, _ = call
    from datetime import UTC, datetime

    from aegisflow.usage.reserve import reserve

    # 16:59 UTC là 23:59 ở múi giờ cấu hình Asia/Ho_Chi_Minh.
    before_midnight = datetime(2026, 1, 1, 16, 59, tzinfo=UTC)
    old_funds = lock_funds(db, CallScope(project_id=p), defaults=DEFAULTS, now=before_midnight)
    assert next(f for f in old_funds if f.scope == "project_day").limit_tokens == 100
    reserve(db, "before-midnight", old_funds, 1, project_id=p, now=before_midnight)
    change(db, p, tokens=222, at=before_midnight)
    after_midnight = datetime(2026, 1, 1, 17, 1, tzinfo=UTC)
    new_funds = lock_funds(db, CallScope(project_id=p), defaults=DEFAULTS, now=after_midnight)
    assert next(f for f in new_funds if f.scope == "project_day").limit_tokens == 222
    reserve(db, "after-midnight", new_funds, 1, project_id=p, now=after_midnight)
    periods = db.execute(
        select(t.budget_fund.c.period, t.budget_fund.c.limit_tokens)
        .where(t.budget_fund.c.scope == "project_day")
        .order_by(t.budget_fund.c.period)
    ).all()
    by_day = {r.period: r.limit_tokens for r in periods}
    assert {day: by_day[day] for day in ("2026-01-01", "2026-01-02")} == {
        "2026-01-01": 222,
        "2026-01-02": 222,
    }
    held_by_day = dict(
        db.execute(
            select(t.budget_fund.c.period, t.budget_fund.c.held_tokens).where(
                t.budget_fund.c.scope == "project_day"
            )
        ).all()
    )
    assert held_by_day["2026-01-01"] == held_by_day["2026-01-02"] == 1
    for statement in (update(t.budget_policy).values(day_tokens=333), delete(t.budget_policy)):
        with pytest.raises(DBAPIError):
            with db.begin_nested():
                db.execute(statement)


def test_active_alert_percentage_once(db, call):
    p, scope, _, _ = call
    change(db, p, tokens=1000, percent=30)
    funds = lock_funds(db, scope, defaults=DEFAULTS, now=NOW)
    reserve(db, "first", funds, 300, project_id=p, now=NOW)
    reserve(db, "second", funds, 1, project_id=p, now=NOW)
    alerts = db.execute(select(t.event).where(t.event.c.type == "budget.alert")).all()
    assert [e.payload["percent"] for e in alerts] == [30]


@pytest.mark.parametrize("change_first", [True, False])
def test_change_against_reserve_twenty_rounds(engine, db, make_project, change_first):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from sqlalchemy import text

    p = make_project("race")
    db.execute(insert(t.actor).values(id="owner", kind="owner", name="Owner"))
    db.commit()
    for round_ in range(20):
        at = NOW + timedelta(days=round_)
        barrier = Barrier(2, timeout=10)

        def writer(at=at, barrier=barrier, round_=round_):
            with engine.begin() as conn:
                conn.execute(text("SET LOCAL lock_timeout = '8s'"))
                if change_first:
                    change(conn, p, revision=round_, tokens=200, at=at)
                    barrier.wait()
                else:
                    barrier.wait()
                    change(conn, p, revision=round_, tokens=200, at=at)

        def claimant(at=at, barrier=barrier, round_=round_):
            with engine.begin() as conn:
                conn.execute(text("SET LOCAL lock_timeout = '8s'"))
                if not change_first:
                    funds = lock_funds(conn, CallScope(project_id=p), defaults=DEFAULTS, now=at)
                    reserve(conn, f"call-{round_}", funds, 100, project_id=p, now=at)
                    barrier.wait()
                else:
                    barrier.wait()
                    funds = lock_funds(conn, CallScope(project_id=p), defaults=DEFAULTS, now=at)
                    reserve(conn, f"call-{round_}", funds, 100, project_id=p, now=at)

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = (pool.submit(writer), pool.submit(claimant))
            for future in futures:
                future.result(timeout=15)
        with engine.begin() as conn:
            funds = lock_funds(conn, CallScope(project_id=p), defaults=DEFAULTS, now=at)
            f = next(f for f in funds if f.scope == "project_day")
            assert (f.limit_tokens, f.held_tokens) == (200, 100)
            result = reserve(conn, f"raised-{round_}", funds, 100, project_id=p, now=at)
            assert not isinstance(result, Refused)
            assert conn.scalar(select(t.budget_fund.c.held_tokens).where(t.budget_fund.c.id == f.id)) == 200


def test_two_changes_same_revision(engine, db, make_project):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    p = make_project("conflict")
    db.execute(insert(t.actor).values(id="owner", kind="owner", name="Owner"))
    db.commit()
    barrier = Barrier(2, timeout=10)

    def writer(tokens):
        try:
            with engine.begin() as conn:
                barrier.wait()
                change(conn, p, tokens=tokens)
            return "ok"
        except PolicyConflict:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(writer, (200, 300))) == ["conflict", "ok"]
    assert db.scalar(select(t.budget_policy.c.revision)) == 1
    assert len(db.execute(select(t.budget_policy)).all()) == 1


def test_policy_query_uses_indexes_for_twenty_thousand_rows(db):
    from sqlalchemy import text

    from aegisflow.usage.policy_rows import ACTIVE_POLICY_SQL

    db.execute(insert(t.actor).values(id="owner", kind="owner", name="Owner"))
    db.execute(insert(t.project), [dict(id=f"policy-{i}", name="Policy") for i in range(1000)])
    db.execute(
        insert(t.budget_policy),
        [
            dict(
                project_id=f"policy-{i}",
                revision=r,
                day_tokens=100 + r,
                alert_percent=50,
                actor_id="owner",
                reason="Kiểm thử",
            )
            for i in range(1000)
            for r in range(1, 21)
        ]
        + [
            dict(
                project_id=None,
                revision=1,
                day_tokens=1000,
                alert_percent=60,
                actor_id="owner",
                reason="Kiểm thử",
            )
        ],
    )
    db.execute(text("ANALYZE budget_policy"))
    plan = db.execute(
        text("EXPLAIN (ANALYZE, FORMAT JSON) " + ACTIVE_POLICY_SQL), {"project_id": "policy-500"}
    ).scalar_one()[0]

    def nodes(node):
        yield node
        for child in node.get("Plans", ()):
            yield from nodes(child)

    scans = [n for n in nodes(plan["Plan"]) if n.get("Relation Name") == "budget_policy"]
    assert len(scans) == 2
    assert all(n["Node Type"] in ("Index Scan", "Index Only Scan") for n in scans)
    assert all(n["Actual Rows"] == 1 for n in scans)
    assert active_policy(db, DEFAULTS, "policy-500").project_day_tokens == 120
    print(
        "PostgreSQL=",
        db.dialect.server_version_info,
        "active_policy EXPLAIN:",
        [(n["Node Type"], n["Index Name"], n["Actual Rows"]) for n in scans],
        "execution_ms=",
        plan["Execution Time"],
    )


def test_policy_migration_roundtrip_with_data(engine, db, make_project):
    from alembic import command

    from aegisflow.db.migrate import alembic_config, migrate

    p = make_project("migration")
    db.execute(insert(t.actor).values(id="owner", kind="owner", name="Owner"))
    change(db, p)
    db.commit()
    with engine.begin() as conn:
        assert conn.scalar(select(t.budget_policy.c.revision)) == 1
        command.downgrade(alembic_config(conn), "0008_ui_baseline")
        assert conn.scalar(select(t.project.c.id).where(t.project.c.id == p)) == p
        migrate(conn)
        change(conn, p, tokens=333)
        assert conn.scalar(select(t.budget_policy.c.day_tokens)) == 333


def test_global_and_project_schema_constraints(db, make_project):
    p = make_project("constraints")
    db.execute(insert(t.actor).values(id="owner", kind="owner", name="Owner"))
    base = dict(
        project_id=None, revision=1, day_tokens=100, alert_percent=50, actor_id="owner", reason="Kiểm thử"
    )
    for field, value in (
        ("day_tokens", 0),
        ("revision", 0),
        ("alert_percent", 0),
        ("alert_percent", 101),
        ("reason", " \t\n"),
        ("reason", "x" * 501),
    ):
        with pytest.raises(DBAPIError):
            with db.begin_nested():
                db.execute(insert(t.budget_policy).values(base | {field: value}))
    db.execute(insert(t.budget_policy).values(base))
    with pytest.raises(DBAPIError):
        with db.begin_nested():
            db.execute(insert(t.budget_policy).values(base))
    db.execute(insert(t.budget_policy).values(base | {"project_id": p}))
