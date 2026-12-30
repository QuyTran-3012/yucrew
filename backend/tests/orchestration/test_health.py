from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier

from sqlalchemy import func, select, update

from aegisflow.db import tables as t
from aegisflow.orchestration.health import beat, readiness, stop, sweep_incidents
from aegisflow.orchestration.policy import EnginePolicy

NOW = datetime(2026, 1, 1, tzinfo=UTC)
POLICY = EnginePolicy()


def test_heartbeat_limits_and_stop(db):
    assert readiness(db, policy=POLICY, now=NOW).worker == "never"
    beat(db, "worker", now=NOW)
    beat(db, "worker", now=NOW + timedelta(seconds=1))
    assert db.scalar(select(t.worker_heartbeat.c.started_at)) == NOW
    for seconds, expected in [(59, "ok"), (60, "ok"), (61, "lost")]:
        assert readiness(db, policy=POLICY, now=NOW + timedelta(seconds=1 + seconds)).worker == expected
    stop(db, "worker", now=NOW + timedelta(seconds=2))
    for seconds, expected in [(59, "ok"), (60, "ok"), (61, "lost")]:
        assert readiness(db, policy=POLICY, now=NOW + timedelta(seconds=2 + seconds)).worker == expected


def test_unclaimed_limits_and_incident_events(engine, run_seed):
    p, r, run = run_seed()
    with engine.begin() as conn:
        conn.execute(
            update(t.stage_run)
            .where(t.stage_run.c.id == run)
            .values(queued_at=NOW, not_before=NOW + timedelta(seconds=10))
        )
        for seconds, count in [(299, 0), (300, 0), (301, 1)]:
            assert (
                readiness(conn, policy=POLICY, now=NOW + timedelta(seconds=10 + seconds)).unclaimed == count
            )
        for _ in range(10):
            sweep_incidents(conn, policy=POLICY, now=NOW + timedelta(seconds=311))
        assert (
            conn.scalar(
                select(func.count())
                .select_from(t.incident)
                .where(t.incident.c.subject == run, t.incident.c.closed_at.is_(None))
            )
            == 1
        )
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == run).values(status="running"))
        for _ in range(10):
            sweep_incidents(conn, policy=POLICY, now=NOW + timedelta(seconds=312))
        assert list(
            conn.scalars(
                select(t.event.c.type)
                .where(t.event.c.project_id == p, t.event.c.type.in_(("incident.opened", "incident.closed")))
                .order_by(t.event.c.stream_seq)
            )
        ) == ["incident.opened", "incident.closed"]


def test_worker_incident_recovers(db):
    beat(db, "worker", now=NOW)
    assert sweep_incidents(db, policy=POLICY, now=NOW + timedelta(seconds=60)) == (0, 0)
    assert sweep_incidents(db, policy=POLICY, now=NOW + timedelta(seconds=61)) == (1, 0)
    beat(db, "worker", now=NOW + timedelta(seconds=62))
    assert sweep_incidents(db, policy=POLICY, now=NOW + timedelta(seconds=62)) == (0, 1)


def test_concurrent_sweeps_open_once(engine, run_seed):
    _, _, run = run_seed()
    with engine.begin() as conn:
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == run).values(queued_at=NOW))
    barrier = Barrier(2, timeout=10)

    def sweep():
        with engine.begin() as conn:
            barrier.wait()
            return sweep_incidents(conn, policy=POLICY, now=NOW + timedelta(seconds=301))

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: sweep(), range(2)))
    assert sum(result[0] for result in results) == 1
    with engine.connect() as conn:
        assert (
            conn.scalar(
                select(func.count())
                .select_from(t.incident)
                .where(t.incident.c.subject == run, t.incident.c.closed_at.is_(None))
            )
            == 1
        )


def test_readiness_filters_requests_and_reports_service(engine, run_seed):
    from sqlalchemy import insert

    p, r, run = run_seed(status="paused")
    with engine.begin() as conn:
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == run).values(queued_at=NOW))
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        stmt = pg_insert(t.service_state).values(singleton=True, paused=True)
        conn.execute(
            stmt.on_conflict_do_update(index_elements=[t.service_state.c.singleton], set_={"paused": True})
        )
        conn.execute(
            insert(t.external_operation).values(
                project_id=p, request_id=r, id="op", kind="pr", status="unknown"
            )
        )
        health = readiness(conn, policy=POLICY, now=NOW + timedelta(seconds=301))
        assert (health.unclaimed, health.service_paused, health.pending_operations) == (0, True, 1)
        conn.execute(update(t.request).where(t.request.c.id == r).values(status="running"))
        assert readiness(conn, policy=POLICY, now=NOW + timedelta(seconds=301)).unclaimed == 1


def test_pending_usage_incident_closes_after_resolution(engine, run_seed):
    from sqlalchemy import insert

    from aegisflow.usage.funds import CallScope, lock_funds
    from aegisflow.usage.policy import BudgetPolicy
    from aegisflow.usage.reserve import mark_unknown, reserve, resolve
    from tests.usage import assert_invariant

    project, request, run = run_seed()
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id="owner", kind="owner", name="Owner"))
        conn.execute(
            insert(t.attempt).values(
                project_id=project,
                request_id=request,
                stage_run_id=run,
                id="pending-attempt",
                generation=1,
                policy_epoch=0,
            )
        )
        funds = lock_funds(
            conn, CallScope(project_id=project, request_id=request), defaults=BudgetPolicy(), now=NOW
        )
        reserve(
            conn,
            "pending-call",
            funds,
            10,
            project_id=project,
            request_id=request,
            attempt_id="pending-attempt",
            now=NOW,
        )
        mark_unknown(conn, project, "pending-call", now=NOW)
        instant = NOW + timedelta(hours=25)
        sweep_incidents(conn, policy=POLICY, now=instant)
        sweep_incidents(conn, policy=POLICY, now=instant)
        subject = f"{project}:pending-call"
        assert (
            conn.scalar(
                select(func.count())
                .select_from(t.incident)
                .where(
                    t.incident.c.kind == "usage_pending",
                    t.incident.c.subject == subject,
                    t.incident.c.closed_at.is_(None),
                )
            )
            == 1
        )
        resolve(conn, project, "pending-call", None, actor_id="owner", now=instant)
        sweep_incidents(conn, policy=POLICY, now=instant)
        assert (
            conn.scalar(
                select(t.incident.c.closed_at).where(
                    t.incident.c.kind == "usage_pending", t.incident.c.subject == subject
                )
            )
            == instant
        )
        assert_invariant(conn)


def test_global_budget_incident_opens_and_closes_without_events(db):
    from sqlalchemy import insert

    from aegisflow.usage.funds import day_fund
    from aegisflow.usage.policy import BudgetPolicy, day_of

    budget = BudgetPolicy(global_day_tokens=100)
    fund = day_fund(None, day_of(budget, NOW), budget)
    db.execute(insert(t.budget_fund).values(**fund.model_copy(update={"held_tokens": 80}).model_dump()))
    before = db.scalar(select(func.count()).select_from(t.event))
    sweep_incidents(db, policy=POLICY, budget=budget, now=NOW)
    sweep_incidents(db, policy=POLICY, budget=budget, now=NOW)
    rows = db.execute(select(t.incident).where(t.incident.c.kind == "budget_global")).all()
    assert len(rows) == 1 and rows[0].subject == fund.period and rows[0].closed_at is None
    db.execute(update(t.budget_fund).where(t.budget_fund.c.id == fund.id).values(held_tokens=79))
    sweep_incidents(db, policy=POLICY, budget=budget, now=NOW)
    assert db.scalar(select(t.incident.c.closed_at).where(t.incident.c.id == rows[0].id)) == NOW
    db.execute(update(t.budget_fund).where(t.budget_fund.c.id == fund.id).values(held_tokens=80))
    sweep_incidents(db, policy=POLICY, budget=budget, now=NOW)
    sweep_incidents(db, policy=POLICY, budget=budget, now=NOW + timedelta(days=1))
    assert all(
        row.closed_at is not None
        for row in db.execute(select(t.incident).where(t.incident.c.kind == "budget_global"))
    )
    assert db.scalar(select(func.count()).select_from(t.event)) == before


def test_disk_low_incident_opens_once_and_closes(db):
    for _ in range(2):
        sweep_incidents(db, policy=POLICY, now=NOW, disk_low=True)
    rows = db.execute(select(t.incident).where(t.incident.c.kind == "disk_low")).all()
    assert len(rows) == 1 and rows[0].closed_at is None
    sweep_incidents(db, policy=POLICY, now=NOW, disk_low=False)
    assert db.execute(select(t.incident).where(t.incident.c.kind == "disk_low")).one().closed_at == NOW


def test_global_incident_uses_active_policy(db):
    from sqlalchemy import insert

    from aegisflow.usage.funds import day_fund
    from aegisflow.usage.policy import BudgetPolicy, day_of
    from aegisflow.usage.policy_rows import change_limit

    budget = BudgetPolicy(global_day_tokens=1000)
    db.execute(insert(t.actor).values(id="owner", kind="owner", name="Owner"))
    fund = day_fund(None, day_of(budget, NOW), budget)
    db.execute(insert(t.budget_fund).values(**fund.model_copy(update={"held_tokens": 300}).model_dump()))
    change_limit(
        db,
        budget,
        project_id=None,
        day_tokens=1000,
        alert_percent=30,
        reason="Kiểm thử",
        expected_revision=0,
        actor_id="owner",
        now=NOW,
    )
    sweep_incidents(db, policy=POLICY, budget=budget, now=NOW)
    assert db.execute(select(t.incident).where(t.incident.c.kind == "budget_global")).one().closed_at is None


def test_cli_incidents_follow_latest_attempt_and_close_when_unblocked(engine, run_seed):
    from sqlalchemy import insert

    fixtures = []
    for cli, reason in (
        ("codex", "quota"),
        ("codex", "quota"),
        ("codex", "auth"),
        ("claude", "quota"),
        ("claude", "auth"),
    ):
        p, request, run = run_seed(status="blocked")
        fixtures.append((p, request, run, cli, reason))
    old_cli_case = run_seed(status="blocked")
    p, request, run = old_cli_case
    fixtures.append((p, request, run, "codex", "quota"))
    cancelled_case = run_seed(status="cancelled")
    cp, cr, cancelled_run = cancelled_case
    fixtures.append((cp, cr, cancelled_run, "codex", "auth"))
    with engine.begin() as conn:
        for index, (project, request_id, run_id, cli, reason) in enumerate(fixtures):
            conn.execute(
                update(t.request)
                .where(t.request.c.project_id == project, t.request.c.id == request_id)
                .values(status="cancelled" if request_id == cr else "blocked", blocked_reason=reason)
            )
            attempt_ids = [f"attempt-{index}-new"]
            clis = [cli]
            if request_id == request:
                attempt_ids = [f"attempt-{index}-old", f"attempt-{index}-new"]
                clis = ["claude", "codex"]
            for generation, (attempt_id, attempt_cli) in enumerate(
                zip(attempt_ids, clis, strict=True), start=1
            ):
                conn.execute(
                    insert(t.attempt).values(
                        project_id=project,
                        request_id=request_id,
                        id=attempt_id,
                        stage_run_id=run_id,
                        generation=generation,
                        policy_epoch=0,
                        cli=attempt_cli,
                        started_at=NOW + timedelta(seconds=generation),
                    )
                )
        opened, closed = sweep_incidents(conn, policy=POLICY, now=NOW)
        assert (opened, closed) == (2, 0)
        rows = conn.execute(
            select(t.incident.c.kind, t.incident.c.subject, t.incident.c.closed_at).where(
                t.incident.c.kind.in_(("cli_quota", "cli_auth"))
            )
        ).all()
        assert {(row.kind, row.subject) for row in rows} == {
            ("cli_auth", "codex"),
            ("cli_auth", "claude"),
        }
        assert all(row.closed_at is None for row in rows)
        assert sweep_incidents(conn, policy=POLICY, now=NOW) == (0, 0)
        conn.execute(
            update(t.request)
            .where(t.request.c.status == "blocked")
            .values(status="running", blocked_reason=None)
        )
        assert sweep_incidents(conn, policy=POLICY, now=NOW + timedelta(seconds=1)) == (0, 2)


def test_blocked_quota_does_not_open_cli_incident(engine, run_seed):
    from sqlalchemy import insert

    project, request, run = run_seed(status="blocked")
    with engine.begin() as conn:
        conn.execute(
            update(t.request)
            .where(t.request.c.project_id == project, t.request.c.id == request)
            .values(status="blocked", blocked_reason="quota")
        )
        for generation, cli in ((1, "codex"), (2, "claude")):
            conn.execute(
                insert(t.attempt).values(
                    project_id=project,
                    request_id=request,
                    id=f"cli-attempt-{generation}",
                    stage_run_id=run,
                    generation=generation,
                    policy_epoch=0,
                    cli=cli,
                    started_at=NOW + timedelta(seconds=generation),
                )
            )
        sweep_incidents(conn, policy=POLICY, now=NOW)
        rows = conn.execute(
            select(t.incident.c.kind, t.incident.c.subject).where(
                t.incident.c.kind.in_(("cli_quota", "cli_auth"))
            )
        ).all()
        assert rows == []


def test_quota_incident_tracks_eligible_accounts(db, run_seed):
    from sqlalchemy import insert

    def add(identity, provider, **values):
        db.execute(
            insert(t.runtime_account).values(
                id=identity, provider=provider, label="fake", status="active", **values
            )
        )

    def subjects():
        return set(
            db.scalars(
                select(t.incident.c.subject).where(
                    t.incident.c.kind == "cli_quota", t.incident.c.closed_at.is_(None)
                )
            )
        )

    sweep_incidents(db, policy=POLICY, now=NOW)
    assert subjects() == set()
    add("busy", "anthropic", rate_limited_until=NOW + timedelta(minutes=1))
    sweep_incidents(db, policy=POLICY, now=NOW)
    assert subjects() == set()
    for _ in range(3):
        _, _, run = run_seed()
        db.execute(
            update(t.stage_run)
            .where(t.stage_run.c.id == run)
            .values(reason="quota", not_before=NOW + timedelta(hours=1))
        )
    db.execute(
        update(t.runtime_account)
        .where(t.runtime_account.c.id == "busy")
        .values(quota_exhausted_at=NOW, next_try_at=NOW, rate_limited_until=None)
    )
    for _ in range(3):
        sweep_incidents(db, policy=POLICY, now=NOW)
    assert subjects() == {"claude"}
    assert (
        db.scalar(select(func.count()).select_from(t.incident).where(t.incident.c.kind == "cli_quota")) == 1
    )
    add("c", "anthropic", enabled=False)
    add("d", "anthropic", needs_signin_at=NOW, needs_signin_code="auth")
    sweep_incidents(db, policy=POLICY, now=NOW)
    assert subjects() == {"claude"}
    add("e", "openai", quota_exhausted_at=NOW, next_try_at=NOW)
    sweep_incidents(db, policy=POLICY, now=NOW)
    assert subjects() == {"claude", "codex"}
    db.execute(update(t.runtime_account).where(t.runtime_account.c.id == "c").values(enabled=True))
    sweep_incidents(db, policy=POLICY, now=NOW)
    assert subjects() == {"codex"}
    db.execute(
        update(t.runtime_account)
        .where(t.runtime_account.c.id == "e")
        .values(quota_exhausted_at=None, next_try_at=None)
    )
    sweep_incidents(db, policy=POLICY, now=NOW)
    assert subjects() == set()


def test_pending_ask_incident_opens_and_closes(db, owner):
    from sqlalchemy import insert

    from aegisflow.ask_manager import ledger
    from aegisflow.usage.policy import BudgetPolicy

    db.execute(
        insert(t.runtime_account).values(
            id="ask-account",
            provider="openai",
            label="Fake",
            status="active",
            kind="api_key",
        )
    )
    ledger.hold(
        db,
        call_id="ask-call",
        question_id="ask-question",
        actor_id=owner,
        number=1,
        generation=1,
        account_id="ask-account",
        provider="openai",
        model="fake",
        tier="cheap",
        tokens=100,
        seconds=60,
        project_ids=(),
        sources=(),
        defaults=BudgetPolicy(),
        now=NOW,
    )
    assert ledger.sent(db, "ask-call", 1, now=NOW)
    ledger.mark_unknown(db, "ask-call", now=NOW)
    cutoff = NOW + timedelta(hours=BudgetPolicy().pending_incident_hours)
    assert sweep_incidents(db, policy=POLICY, now=cutoff) == (0, 0)
    assert sweep_incidents(db, policy=POLICY, now=cutoff + timedelta(seconds=1)) == (1, 0)
    assert sweep_incidents(db, policy=POLICY, now=cutoff + timedelta(seconds=1)) == (0, 0)
    incident = db.execute(select(t.incident)).one()
    assert (incident.kind, incident.subject) == ("usage_pending", "ask:ask-call")
    ledger.resolve(db, "ask-call", 100, actor_id=owner, now=cutoff)
    assert sweep_incidents(db, policy=POLICY, now=cutoff + timedelta(seconds=2)) == (0, 1)
