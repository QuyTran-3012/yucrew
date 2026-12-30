from datetime import UTC, datetime, timedelta

from sqlalchemy import func, insert, select, update

from aegisflow.db import tables as t
from aegisflow.usage.funds import CallScope, lock_funds
from aegisflow.usage.reserve import reserve, roll_over, settle
from tests.orchestration.conftest import run_seed as run_seed
from tests.usage.test_reserve import record


def test_timezone_change_at_2330_keeps_existing_reservation_on_its_fund(
    client, signed_in, app, settings, engine, run_seed
):
    p, request, run = run_seed()
    old_settings = settings.model_copy(update={"timezone": "Pacific/Honolulu"})
    app.state.settings = old_settings
    policy = old_settings.budget_policy()
    when = datetime(2026, 1, 2, 9, 30, tzinfo=UTC)
    with engine.begin() as conn:
        conn.execute(
            insert(t.attempt).values(
                project_id=p,
                request_id=request,
                stage_run_id=run,
                id="attempt-zone",
                generation=1,
                policy_epoch=0,
            )
        )
        funds = lock_funds(conn, CallScope(project_id=p), defaults=policy, now=when)
        reserve(
            conn,
            "old-call",
            funds,
            100,
            project_id=p,
            request_id=request,
            attempt_id="attempt-zone",
            defaults=policy,
            now=when,
        )
    assert next(f for f in funds if f.scope == "project_day").period == "2026-01-01"
    path = "/api/v1/settings/timezone"
    changed = client.post(
        path,
        json={"value": "Pacific/Kiritimati", "revision": 0},
        headers=signed_in | {"Idempotency-Key": "change-zone", "If-Match": client.get(path).headers["etag"]},
    )
    assert changed.status_code == 200
    with engine.begin() as conn:
        conn.execute(update(t.audit_log).where(t.audit_log.c.action == "settings.changed").values(at=when))
        new = lock_funds(conn, CallScope(project_id=p), defaults=policy, now=when + timedelta(minutes=1))
        assert next(f for f in new if f.scope == "project_day").period == "2026-01-02"
        reserve(conn, "new-call", new, 10, project_id=p, defaults=policy, now=when)
    with engine.begin() as conn:
        roll_over(conn, p, "old-call", defaults=policy, now=when + timedelta(minutes=2))
        settle(
            conn,
            p,
            "old-call",
            (record(input_total=70, output_total=0),),
            final=True,
            defaults=policy,
            now=when + timedelta(minutes=3),
        )
    with engine.connect() as conn:
        rows = conn.execute(
            select(t.budget_fund.c.period, t.budget_fund.c.spent_tokens, t.budget_fund.c.held_tokens).where(
                t.budget_fund.c.scope == "project_day", t.budget_fund.c.project_id == p
            )
        ).all()
        assert {r.period: (r.spent_tokens, r.held_tokens) for r in rows} == {
            "2026-01-01": (70, 0),
            "2026-01-02": (0, 10),
        }
        assert (
            conn.scalar(
                select(func.count())
                .select_from(t.budget_fund)
                .where(t.budget_fund.c.scope == "project_day", t.budget_fund.c.project_id == p)
            )
            == 2
        )


def test_budget_policy_view_shows_owner_timezone(client, signed_in):
    path = "/api/v1/settings/timezone"
    result = client.post(
        path,
        json={"value": "UTC", "revision": 0},
        headers=signed_in
        | {"Idempotency-Key": "zone-budget-view", "If-Match": client.get(path).headers["etag"]},
    )
    assert result.status_code == 200
    assert client.get("/api/v1/budget-policy").json()["timezone"] == "UTC"


def test_timezone_update_waits_for_existing_policy_transaction(client, signed_in, engine, run_seed, app):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from time import monotonic

    from sqlalchemy import text

    from aegisflow.usage.policy_rows import POLICY_LOCK, policy_lock

    project, request, run = run_seed()
    with engine.begin() as setup:
        setup.execute(
            insert(t.attempt).values(
                project_id=project,
                request_id=request,
                stage_run_id=run,
                id="race-attempt",
                generation=1,
                policy_epoch=0,
            )
        )
    path = "/api/v1/settings/timezone"
    etag = client.get(path).headers["etag"]
    started = Event()

    def change():
        started.set()
        return client.post(
            path,
            json={"value": "UTC", "revision": 0},
            headers=signed_in | {"Idempotency-Key": "policy-serialized", "If-Match": etag},
        )

    with engine.connect() as conn, conn.begin():
        policy_lock(conn)
        with ThreadPoolExecutor(max_workers=1) as executor:
            pending = executor.submit(change)
            assert started.wait(5)
            deadline = monotonic() + 5
            waiting = False
            while monotonic() < deadline:
                with engine.connect() as observer:
                    waiting = bool(
                        observer.scalar(
                            text(
                                "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' "
                                "AND classid = 0 AND objid = :key AND objsubid = 1 AND NOT granted)"
                            ),
                            {"key": POLICY_LOCK},
                        )
                    )
                if waiting:
                    break
                if pending.done():
                    break
                Event().wait(0.01)
            assert waiting and not pending.done()
            policy = app.state.settings.budget_policy()
            funds = lock_funds(conn, CallScope(project_id=project), defaults=policy)
            reserve(
                conn,
                "race-call",
                funds,
                100,
                project_id=project,
                request_id=request,
                attempt_id="race-attempt",
            )
            conn.commit()
            assert pending.result(timeout=10).status_code == 200
    with engine.begin() as conn:
        at = conn.scalar(select(t.audit_log.c.at).where(t.audit_log.c.action == "settings.changed"))
        created = conn.scalar(select(t.reservation.c.created_at).where(t.reservation.c.id == "race-call"))
        assert at >= created
        changed_at = conn.scalar(
            select(t.safe_setting.c.changed_at).where(t.safe_setting.c.key == "timezone")
        )
        assert changed_at >= created
        roll_over(conn, project, "race-call", defaults=policy, now=created + timedelta(days=2))
        settle(conn, project, "race-call", (record(input_total=70, output_total=0),), final=True)
        project_funds = conn.execute(
            select(t.budget_fund.c.period, t.budget_fund.c.spent_tokens).where(
                t.budget_fund.c.project_id == project, t.budget_fund.c.scope == "project_day"
            )
        ).all()
        assert len(project_funds) == 1
        assert project_funds[0].spent_tokens == 70


def test_same_timezone_does_not_block_normal_rollover(client, signed_in, app, settings, engine, run_seed):
    p, request, run = run_seed()
    settings = settings.model_copy(update={"timezone": "UTC"})
    app.state.settings = settings
    policy = settings.budget_policy()
    start = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    with engine.begin() as conn:
        conn.execute(
            insert(t.attempt).values(
                project_id=p,
                request_id=request,
                stage_run_id=run,
                id="attempt-noop",
                generation=1,
                policy_epoch=0,
            )
        )
        funds = lock_funds(conn, CallScope(project_id=p), defaults=policy, now=start)
        reserve(
            conn,
            "call-noop",
            funds,
            100,
            project_id=p,
            request_id=request,
            attempt_id="attempt-noop",
            now=start,
        )
    path = "/api/v1/settings/timezone"
    result = client.post(
        path,
        json={"value": "UTC", "revision": 0},
        headers=signed_in | {"Idempotency-Key": "zone-noop", "If-Match": client.get(path).headers["etag"]},
    )
    assert result.status_code == 200
    with engine.begin() as conn:
        conn.execute(update(t.audit_log).where(t.audit_log.c.action == "settings.changed").values(at=start))
        roll_over(conn, p, "call-noop", defaults=policy, now=start + timedelta(days=1))
        periods = conn.execute(
            select(t.budget_fund.c.period, t.budget_fund.c.held_tokens).where(
                t.budget_fund.c.project_id == p, t.budget_fund.c.scope == "project_day"
            )
        ).all()
        assert {row.period: row.held_tokens for row in periods} == {"2026-01-01": 0, "2026-01-02": 100}
