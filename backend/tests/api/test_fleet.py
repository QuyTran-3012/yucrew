import pytest


def test_empty_fleet_and_project_access(client, signed_in, member_project, make_project):
    project = member_project("Fleet")
    hidden = make_project("Hidden fleet")
    response = client.get(f"/api/v1/fleet?projectId={project}")
    assert response.status_code == 200
    body = response.json()
    assert body["unknownStages"] == 0
    assert [row["role"] for row in body["rows"]] == ["manager"]
    assert body["rows"][0]["tokens24h"] == 0
    assert client.get(f"/api/v1/fleet?projectId={hidden}").status_code == 404


def test_windows_running_and_missing_usage(engine, member_project, seed_gate, app):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import insert, select, update

    from aegisflow.api.fleet import _load_fleet
    from aegisflow.db import tables as t

    project = member_project("Windows")
    seed_gate(project)
    now = datetime.now(UTC)
    with engine.begin() as conn:
        base = conn.execute(select(t.attempt).where(t.attempt.c.project_id == project)).first()
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.id == base.id)
            .values(executor="real", outcome="failed", ended_at=now - timedelta(days=7))
        )
        for index in range(9):
            conn.execute(
                insert(t.attempt).values(
                    project_id=project,
                    id=f"fleet-{index}",
                    stage_run_id=base.stage_run_id,
                    request_id=base.request_id,
                    generation=index + 2,
                    policy_epoch=1,
                    executor="real",
                    outcome="passed",
                    ended_at=now - timedelta(days=14 if index == 0 else 1),
                )
            )
        conn.execute(
            insert(t.attempt).values(
                project_id=project,
                id="fleet-running",
                stage_run_id=base.stage_run_id,
                request_id=base.request_id,
                generation=11,
                policy_epoch=1,
                executor="simulated",
                started_at=now - timedelta(hours=1),
            )
        )
        conn.execute(
            insert(t.reservation).values(
                project_id=project,
                id="fleet-reservation",
                request_id=base.request_id,
                attempt_id="fleet-1",
                status="settled",
                reserved_tokens=1,
                spent_tokens=0,
                settled_at=now - timedelta(hours=1),
            )
        )
        fleet = _load_fleet(conn, app.state.registry, (project,), now)
    row = next(x for x in fleet.rows if x.role == "worker")
    assert row.current.valid == 9
    assert row.current.passed == 8
    assert row.current.rate == 8 / 9
    assert row.previous.valid == 1
    assert row.previous.rate is None
    assert row.state == "running"
    assert row.sources == ("real", "simulated")
    assert row.tokens24h is None
    assert row.missingUsage24h == 1


def test_ended_real_attempt_without_usage_or_reservation_is_not_missing(
    engine, member_project, seed_gate, app
):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import select, update

    from aegisflow.api.fleet import _load_fleet
    from aegisflow.db import tables as t

    project = member_project("No receipt")
    seed_gate(project)
    now = datetime(2026, 12, 26, tzinfo=UTC)
    with engine.begin() as conn:
        base = conn.execute(select(t.attempt).where(t.attempt.c.project_id == project)).first()
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.id == base.id)
            .values(executor="real", outcome="passed", ended_at=now - timedelta(hours=1))
        )
        fleet = _load_fleet(conn, app.state.registry, (project,), now)
    row = next(x for x in fleet.rows if x.role == "worker")
    assert row.tokens24h == 0
    assert row.missingUsage24h == 0


def test_cost_includes_cancelled_and_quota(engine, member_project, seed_gate, app):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import insert, select, update

    from aegisflow.api.fleet import _load_fleet
    from aegisflow.api.usage_views import _row, load_calls
    from aegisflow.db import tables as t

    project = member_project("Cost")
    seed_gate(project)
    now = datetime(2026, 12, 26, tzinfo=UTC)
    with engine.begin() as conn:
        base = conn.execute(select(t.attempt).where(t.attempt.c.project_id == project)).first()
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.id == base.id)
            .values(executor="real", outcome="cancelled", ended_at=now - timedelta(hours=1))
        )
        conn.execute(
            insert(t.attempt).values(
                project_id=project,
                id="quota-attempt",
                stage_run_id=base.stage_run_id,
                request_id=base.request_id,
                generation=2,
                policy_epoch=1,
                executor="real",
                outcome="quota",
                ended_at=now - timedelta(hours=1),
            )
        )
        for index, attempt in enumerate((base.id, "quota-attempt")):
            call = f"fleet-call-{index}"
            conn.execute(
                insert(t.usage_record).values(
                    project_id=project,
                    id=call,
                    attempt_id=attempt,
                    provider="provider",
                    source_namespace="source",
                    provider_call_id=call,
                    payload=dict(
                        provider="provider",
                        source_namespace="source",
                        provider_call_id=call,
                        input_total=10,
                        output_total=5,
                        observed_at=(now - timedelta(hours=1)).isoformat(),
                    ),
                )
            )
        fleet = _load_fleet(conn, app.state.registry, (project,), now)
        calls, tariffs = load_calls(
            None,
            None,
            None,
            "project",
            connection=conn,
            project_ids=(project,),
            observed_since=now - timedelta(days=1),
            observed_before=now,
            executor="real",
            projects_already_checked=True,
        )
        total = _row(None, None, calls, tariffs)
    row = next(x for x in fleet.rows if x.role == "worker")
    assert row.current.valid == 0
    assert row.tokens24h == total.spent == 30
    assert row.missingUsage24h == 0
    assert row.cost24h is None


def test_fleet_cost_matches_project_summary_and_currency(
    client, signed_in, member_project, seed_gate, engine
):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import insert, select, update

    from aegisflow.db import tables as t

    project = member_project("Fleet parity")
    gate = seed_gate(project)
    now = datetime.now(UTC)
    with engine.begin() as conn:
        base = conn.execute(select(t.attempt).where(t.attempt.c.project_id == project)).first()
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.id == base.id)
            .values(executor="real", outcome="failed", ended_at=now - timedelta(hours=1), model="m")
        )
        conn.execute(
            insert(t.attempt).values(
                project_id=project,
                id="parity-retry",
                stage_run_id=base.stage_run_id,
                request_id=gate.request_id,
                generation=2,
                policy_epoch=1,
                executor="real",
                outcome="passed",
                ended_at=now - timedelta(hours=1),
                model="m",
            )
        )
        conn.execute(
            insert(t.tariff).values(
                provider="provider",
                model="m",
                revision="v1",
                effective_from=datetime(2025, 1, 1, tzinfo=UTC),
                currency="USD",
                prices=dict(input="1", cache_read="1", cache_write="1", output="1"),
            )
        )
        for index, attempt_id in enumerate((base.id, "parity-retry")):
            conn.execute(
                insert(t.usage_record).values(
                    project_id=project,
                    id=f"parity-call-{index}",
                    attempt_id=attempt_id,
                    provider="provider",
                    source_namespace="test",
                    provider_call_id=f"parity-call-{index}",
                    payload=dict(
                        provider="provider",
                        source_namespace="test",
                        provider_call_id=f"parity-call-{index}",
                        model="m",
                        input_total=10,
                        output_total=5,
                        observed_at=(now - timedelta(hours=1)).isoformat(),
                    ),
                )
            )
    fleet = client.get("/api/v1/fleet", params={"projectId": project}).json()
    summary = client.get(f"/api/v1/projects/{project}/usage/summary?by=stage").json()["total"]
    rows = [row for row in fleet["rows"] if row["role"] != "manager"]
    assert sum(row["tokens24h"] or 0 for row in rows) == summary["spent"] == 30
    assert rows[0]["cost24h"] == summary["cost"]


def test_fleet_without_project_id_only_counts_member_projects(
    client, signed_in, member_project, make_project, seed_gate, engine
):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import insert, select, update

    from aegisflow.db import tables as t

    member = member_project("Fleet member")
    hidden = make_project("Fleet hidden")
    now = datetime.now(UTC)
    for project, call_id, tokens in ((member, "member-call", 3), (hidden, "hidden-call", 90)):
        seed_gate(project)
        with engine.begin() as conn:
            attempt = conn.execute(select(t.attempt).where(t.attempt.c.project_id == project)).first()
            conn.execute(
                update(t.attempt)
                .where(t.attempt.c.id == attempt.id)
                .values(executor="real", outcome="passed", ended_at=now - timedelta(hours=1))
            )
            conn.execute(
                insert(t.usage_record).values(
                    project_id=project,
                    id=call_id,
                    attempt_id=attempt.id,
                    provider="provider",
                    source_namespace="test",
                    provider_call_id=call_id,
                    payload=dict(
                        provider="provider",
                        source_namespace="test",
                        provider_call_id=call_id,
                        input_total=tokens,
                        output_total=0,
                        observed_at=(now - timedelta(hours=1)).isoformat(),
                    ),
                )
            )
    fleet = client.get("/api/v1/fleet").json()
    assert sum(row["tokens24h"] or 0 for row in fleet["rows"]) == 3, [
        (row["role"], row["tokens24h"], row["missingUsage24h"], row["sources"]) for row in fleet["rows"]
    ]


@pytest.mark.parametrize("count, expected_rate", ((4, None), (5, 0.4)))
def test_rate_threshold_applies_to_both_windows(engine, member_project, seed_gate, app, count, expected_rate):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import insert, select

    from aegisflow.api.fleet import _load_fleet
    from aegisflow.db import tables as t

    project = member_project(f"Threshold {count}")
    seed_gate(project)
    now = datetime(2026, 12, 26, tzinfo=UTC)
    with engine.begin() as conn:
        base = conn.execute(select(t.attempt).where(t.attempt.c.project_id == project)).first()
        for window, offset in (("current", 1), ("previous", 8)):
            for index in range(count):
                if window == "current" and index == 0:
                    conn.execute(
                        t.attempt.update()
                        .where(t.attempt.c.id == base.id)
                        .values(
                            executor="real",
                            outcome="failed",
                            ended_at=now - timedelta(days=offset),
                        )
                    )
                    continue
                conn.execute(
                    insert(t.attempt).values(
                        project_id=project,
                        id=f"threshold-{window}-{index}",
                        stage_run_id=base.stage_run_id,
                        request_id=base.request_id,
                        generation=index + (1 if window == "current" else count + 1),
                        policy_epoch=1,
                        executor="real",
                        outcome="passed" if index % 2 else "failed",
                        ended_at=now - timedelta(days=offset),
                    )
                )
        fleet = _load_fleet(conn, app.state.registry, (project,), now)
    row = next(x for x in fleet.rows if x.role == "worker")
    assert row.current.valid == count and row.current.rate == expected_rate
    assert row.previous.valid == count and row.previous.rate == expected_rate


def test_window_boundaries_and_failed_retry_are_counted(engine, member_project, seed_gate, app):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import insert, select

    from aegisflow.api.fleet import _load_fleet
    from aegisflow.db import tables as t

    project = member_project("Fleet boundaries")
    seed_gate(project)
    now = datetime(2026, 12, 26, tzinfo=UTC)
    with engine.begin() as conn:
        base = conn.execute(select(t.attempt).where(t.attempt.c.project_id == project)).first()
        conn.execute(
            insert(t.attempt).values(
                project_id=project,
                id="boundary-current",
                stage_run_id=base.stage_run_id,
                request_id=base.request_id,
                generation=2,
                policy_epoch=1,
                executor="real",
                outcome="failed",
                ended_at=now - timedelta(days=7),
            )
        )
        conn.execute(
            insert(t.attempt).values(
                project_id=project,
                id="boundary-previous",
                stage_run_id=base.stage_run_id,
                request_id=base.request_id,
                generation=3,
                policy_epoch=1,
                executor="real",
                outcome="passed",
                ended_at=now - timedelta(days=14),
            )
        )
        conn.execute(
            insert(t.attempt).values(
                project_id=project,
                id="boundary-outside",
                stage_run_id=base.stage_run_id,
                request_id=base.request_id,
                generation=4,
                policy_epoch=1,
                executor="real",
                outcome="passed",
                ended_at=now - timedelta(days=14, seconds=1),
            )
        )
        fleet = _load_fleet(conn, app.state.registry, (project,), now)
    row = next(x for x in fleet.rows if x.role == "worker")
    assert row.current.valid == 1 and row.previous.valid == 1


def test_unknown_stage_and_constant_query_count(engine, member_project, seed_gate, app):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import event, func, insert, select, update

    from aegisflow.api.fleet import _load_fleet
    from aegisflow.db import tables as t

    project = member_project("Query count")
    seed_gate(project)
    now = datetime(2026, 12, 26, tzinfo=UTC)
    counts = []

    def count(*args):
        counts[-1] += 1

    with engine.begin() as conn:
        base = conn.execute(select(t.attempt).where(t.attempt.c.project_id == project)).first()
        conn.execute(
            update(t.stage_run).where(t.stage_run.c.id == base.stage_run_id).values(stage_id="obsolete")
        )
        conn.execute(
            update(t.attempt).where(t.attempt.c.id == base.id).values(ended_at=now - timedelta(hours=1))
        )
        for size in (5, 60):
            existing = conn.scalar(
                select(func.count()).select_from(t.attempt).where(t.attempt.c.project_id == project)
            )
            for index in range(existing, size):
                conn.execute(
                    insert(t.attempt).values(
                        project_id=project,
                        id=f"unknown-{index}",
                        stage_run_id=base.stage_run_id,
                        request_id=base.request_id,
                        generation=index + 1,
                        policy_epoch=1,
                        ended_at=now - timedelta(hours=1),
                    )
                )
            counts.append(0)
            event.listen(engine, "before_cursor_execute", count)
            try:
                result = _load_fleet(conn, app.state.registry, (project,), now)
            finally:
                event.remove(engine, "before_cursor_execute", count)
            assert result.unknownStages == size
            assert [row.role for row in result.rows] == ["manager"]
    assert counts[0] == counts[1]


def test_rate_thresholds_and_manager_decisions(engine, member_project, seed_gate, app):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import insert, select, update

    from aegisflow.api.fleet import _load_fleet
    from aegisflow.db import tables as t

    project = member_project("Thresholds")
    seed_gate(project)
    now = datetime(2026, 12, 26, tzinfo=UTC)
    with engine.begin() as conn:
        base = conn.execute(select(t.attempt).where(t.attempt.c.project_id == project)).first()
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.id == base.id)
            .values(executor="unknown", ended_at=now - timedelta(days=1))
        )
        for index in range(9):
            conn.execute(
                insert(t.attempt).values(
                    project_id=project,
                    id=f"threshold-{index}",
                    stage_run_id=base.stage_run_id,
                    request_id=base.request_id,
                    generation=index + 2,
                    policy_epoch=1,
                    executor="real",
                    outcome="passed" if index % 2 else "failed",
                    ended_at=now - timedelta(days=1 if index < 5 else 8),
                )
            )
        conn.execute(
            insert(t.manager_decision).values(
                project_id=project,
                id="decision-1",
                request_id=base.request_id,
                code="test",
                cause="test",
                action="test",
                remaining_retries=0,
                at=now - timedelta(days=1),
            )
        )
        fleet = _load_fleet(conn, app.state.registry, (project,), now)
    manager = next(x for x in fleet.rows if x.role == "manager")
    row = next(x for x in fleet.rows if x.role == "worker")
    assert manager.decisions7d == 1
    assert row.current.valid == 5 and row.current.rate == 2 / 5
    assert row.previous.valid == 4 and row.previous.rate is None
    assert row.change is None
    assert row.sources == ("real", "unknown")
