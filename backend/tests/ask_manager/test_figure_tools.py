import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import event, insert, select, text, update

from aegisflow.api.fleet import load_fleet
from aegisflow.ask_manager.access import resolve
from aegisflow.ask_manager.figure_tools import (
    CostSummaryArgs,
    FleetStatsArgs,
    accounts_status,
    cost_summary,
    fleet_stats,
)
from aegisflow.ask_manager.sources import unavailable
from aegisflow.db import tables as t
from aegisflow.orchestration.registry import load_registry

REGISTRY = load_registry(Path(__file__).resolve().parents[3])


def _stage_for_role(role: str) -> str:
    return next(stage_id for stage_id, stage in REGISTRY.stages.items() if stage.role == role)


def _seed_attempts(engine, seeded, count: int, *, role: str, now: datetime, prefix: str) -> None:
    stage_id = _stage_for_role(role)
    with engine.begin() as conn:
        base = conn.execute(select(t.attempt).where(t.attempt.c.id == seeded.request_id)).first()
        if base is None:
            base = conn.execute(
                select(t.attempt).where(
                    t.attempt.c.project_id == seeded.project_id,
                    t.attempt.c.request_id == seeded.request_id,
                )
            ).first()
        assert base is not None
        conn.execute(
            update(t.stage_run).where(t.stage_run.c.id == base.stage_run_id).values(stage_id=stage_id)
        )
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.id == base.id)
            .values(executor="real", outcome="passed", ended_at=now - timedelta(hours=1))
        )
        for index in range(1, count):
            conn.execute(
                insert(t.attempt).values(
                    project_id=seeded.project_id,
                    id=f"{prefix}-{index}",
                    stage_run_id=base.stage_run_id,
                    request_id=seeded.request_id,
                    generation=index + 1,
                    policy_epoch=1,
                    executor="real",
                    outcome="passed" if index % 3 else "failed",
                    ended_at=now - timedelta(hours=1),
                )
            )


def _public_summary_row(row: dict[str, object]) -> tuple[object, ...]:
    return tuple(
        row[key]
        for key in (
            "key",
            "calls",
            "missingCalls",
            "spent",
            "input",
            "cacheRead",
            "cacheWrite",
            "output",
            "failedTokens",
            "repairTokens",
            "cost",
            "unpricedCalls",
        )
    )


def test_fleet_matches_screen_in_read_only_transaction(engine, owner, member_project):
    member_project("Visible")
    now = datetime.now(UTC)
    with engine.connect() as conn:
        scope = resolve(conn, owner, None)
        conn.commit()
        conn.execute(text("SET TRANSACTION READ ONLY"))
        expected = load_fleet(conn, REGISTRY, scope.project_ids, now)
        result = fleet_stats(conn, scope, FleetStatsArgs(), REGISTRY, now)
        assert result.sources and unavailable(conn, owner, result.sources) == ()
        assert len(result.rows) == len(expected)
        assert result.rows[0][0] == expected[0].role
        assert result.rows[0][1:4] == (expected[0].current.valid, expected[0].current.passed, "too_few")


def test_accounts_owner_only_and_sensitive_fields_hidden(engine, owner):
    import pytest
    from sqlalchemy import insert

    from aegisflow.api.errors import ApiError
    from aegisflow.ask_manager.figure_tools import accounts_status
    from aegisflow.db import tables as t

    sensitive = "person" + "@" + "example.invalid"
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_account).values(
                id="account-a",
                provider="claude",
                label=sensitive,
                status="active",
                identity_key="fake" + "-key-value",
            )
        )
    with engine.connect() as conn:
        scope = resolve(conn, owner, None)
        conn.commit()
        conn.execute(text("SET TRANSACTION READ ONLY"))
        result = accounts_status(conn, scope)
        assert len(result.rows) == 1
        assert sensitive not in str(result)
        assert "credential" not in str(result)
        assert "account-a" not in str(result)
        assert result.sources and unavailable(conn, owner, result.sources) == ()
        with pytest.raises(ApiError):
            accounts_status(conn, scope.model_copy(update={"is_owner": False}))


def test_cost_empty_matches_screen_and_has_available_sources(engine, owner, member_project):
    from aegisflow.ask_manager.figure_tools import CostSummaryArgs, cost_summary

    member_project("Visible")
    with engine.connect() as conn:
        scope = resolve(conn, owner, None)
        conn.commit()
        conn.execute(text("SET TRANSACTION READ ONLY"))
        result = cost_summary(conn, scope, CostSummaryArgs(), "UTC")
        assert result.rows[-1][0] == "total"
        assert result.rows[-1][1:4] == (0, 0, 0)
        assert result.sources and unavailable(conn, owner, result.sources) == ()


def test_cost_scopes_shared_calls_and_unknown_usage(engine, owner, member_project, make_project):
    from sqlalchemy import insert

    from aegisflow.ask_manager.figure_tools import CostSummaryArgs, cost_summary
    from aegisflow.db import tables as t

    project = member_project("Visible")
    other = make_project("Hidden")
    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_account).values(
                id="cost-account", provider="openai", label="Account", status="active", kind="api_key"
            )
        )
        for number, projects in enumerate(((project,), (project, other), (other,))):
            conn.execute(
                insert(t.ask_call).values(
                    id=f"call-{number}",
                    question_id=f"question-{number}",
                    actor_id=owner,
                    number=1,
                    generation=1,
                    account_id="cost-account",
                    provider="openai",
                    model="fake",
                    tier="cheap",
                    send_state="unknown",
                    deadline_at=now,
                    sent_at=now,
                    status="pending",
                    pending_since=now,
                    reserved_tokens=100,
                )
            )
            conn.execute(
                insert(t.ask_call_project), [dict(call_id=f"call-{number}", project_id=p) for p in projects]
            )
    with engine.connect() as conn:
        scope = resolve(conn, owner, project).model_copy(update={"is_owner": False})
        conn.commit()
        conn.execute(text("SET TRANSACTION READ ONLY"))
        result = cost_summary(conn, scope, CostSummaryArgs(), "UTC", now)
        assert result.rows[-1][1:4] == (1, 1, None)
        assert "Hidden" not in str(result)
        assert result.sources and unavailable(conn, owner, result.sources) == ()


def test_fleet_exposes_screen_usage_columns(engine, owner, member_project):
    member_project("Visible")
    with engine.connect() as conn:
        scope = resolve(conn, owner, None)
        result = fleet_stats(conn, scope, FleetStatsArgs(), REGISTRY)
        assert result.columns[-4:] == ("tokens24h", "cost24h", "missingUsage24h", "change")


def test_cost_reports_period(engine, owner, member_project):
    from aegisflow.ask_manager.figure_tools import CostSummaryArgs, cost_summary

    member_project("Visible")
    now = datetime(2026, 12, 27, tzinfo=UTC)
    with engine.connect() as conn:
        result = cost_summary(conn, resolve(conn, owner, None), CostSummaryArgs(days=7), "UTC", now)
        assert result.text is not None
        assert "2026-12-21" in result.text and "2026-12-27" in result.text


def test_account_rate_limit_takes_precedence_over_quota(engine, owner):
    from datetime import timedelta

    from sqlalchemy import insert

    from aegisflow.ask_manager.figure_tools import accounts_status
    from aegisflow.db import tables as t

    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_account).values(
                id="rate-account",
                provider="claude",
                label="Account",
                status="active",
                quota_exhausted_at=now,
                quota_reset_at=now + timedelta(hours=2),
                next_try_at=now + timedelta(hours=2),
                rate_limited_until=now + timedelta(hours=1),
            )
        )
    with engine.connect() as conn:
        result = accounts_status(conn, resolve(conn, owner, None), now)
        assert result.rows[0][4] == "rate_limited"


def test_fleet_real_rows_match_api_and_simulated_text(
    engine, client, signed_in, owner, member_project, seed_gate
):
    project = member_project("Fleet real")
    now = datetime.now(UTC)  # API tự lấy giờ thật
    first = seed_gate(project)
    second = seed_gate(project)
    _seed_attempts(engine, first, 6, role="developer", now=now, prefix="fleet-developer")
    _seed_attempts(engine, second, 2, role="reviewer", now=now, prefix="fleet-reviewer")
    with engine.connect() as conn:
        scope = resolve(conn, owner, project)
        result = fleet_stats(conn, scope, FleetStatsArgs(project_id=project), REGISTRY, now)
    response = client.get(f"/api/v1/fleet?projectId={project}").json()
    by_role = {row[0]: row for row in result.rows}
    for row in response["rows"]:
        expected = by_role[row["role"]]
        assert expected[1:3] == (row["current"]["valid"], row["current"]["passed"])
        assert expected[3] == (row["current"]["rate"] if row["current"]["rate"] is not None else "too_few")
        assert expected[4:6] == (row["previous"]["valid"], row["previous"]["passed"])
        assert expected[6] == (row["previous"]["rate"] if row["previous"]["rate"] is not None else "too_few")
        assert expected[7:] == (
            row["tokens24h"],
            json.dumps(row["cost24h"], sort_keys=True) if row["cost24h"] is not None else None,
            row["missingUsage24h"],
            row["change"],
        )
    reviewer = by_role["reviewer"]
    assert reviewer[3] == "too_few"
    simulated = member_project("Fleet simulated")
    seeded = seed_gate(simulated)
    with engine.begin() as conn:
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.request_id == seeded.request_id)).first()
        assert attempt is not None
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.id == attempt.id)
            .values(executor="simulated", ended_at=now - timedelta(hours=1))
        )
    with engine.connect() as conn:
        result = fleet_stats(
            conn, resolve(conn, owner, simulated), FleetStatsArgs(project_id=simulated), REGISTRY, now
        )
    assert result.text == "Only simulated runs so far."


def test_fleet_all_scope_and_cost_match_api_without_hidden_project(
    client, signed_in, owner, member_project, make_project, seed_gate, engine
):
    first = member_project("Cost one")
    second = member_project("Cost two")
    hidden = make_project("Cost hidden")
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    seeded = [seed_gate(first), seed_gate(second), seed_gate(hidden)]
    with engine.begin() as conn:
        for project, item, name in zip(
            (first, second, hidden), seeded, ("one", "two", "hidden"), strict=True
        ):
            attempt = conn.execute(select(t.attempt).where(t.attempt.c.request_id == item.request_id)).first()
            assert attempt is not None
            conn.execute(
                update(t.attempt)
                .where(t.attempt.c.id == attempt.id)
                .values(executor="real", outcome="passed", ended_at=now)
            )
            conn.execute(
                insert(t.usage_record).values(
                    project_id=project,
                    id=f"cost-{name}",
                    attempt_id=attempt.id,
                    provider="openai",
                    source_namespace="test",
                    provider_call_id=f"cost-{name}",
                    payload={
                        "provider": "openai",
                        "source_namespace": "test",
                        "provider_call_id": f"cost-{name}",
                        "model": "model-" + name,
                        "input_total": 10,
                        "output_total": 2,
                        "observed_at": now.isoformat(),
                    },
                )
            )
        conn.execute(
            insert(t.runtime_account).values(
                id="figure-account", provider="openai", label="Fake", status="active", kind="api_key"
            )
        )
        for number, projects in ((1, (first,)), (2, (first, second)), (3, (hidden,))):
            conn.execute(
                insert(t.ask_call).values(
                    id=f"figure-ask-{number}",
                    question_id=f"figure-q-{number}",
                    actor_id=owner,
                    number=1,
                    generation=1,
                    account_id="figure-account",
                    provider="openai",
                    model="ask-model",
                    tier="cheap",
                    send_state="answered",
                    deadline_at=now,
                    sent_at=now,
                    status="settled",
                    reserved_tokens=100,
                    settled_at=now,
                    usage={
                        "provider": "openai",
                        "source_namespace": "ask",
                        "provider_call_id": f"figure-ask-{number}",
                        "model": "ask-model",
                        "input_total": 4,
                        "output_total": 1,
                        "observed_at": now.isoformat(),
                    },
                )
            )
            conn.execute(
                insert(t.ask_call_project),
                [dict(call_id=f"figure-ask-{number}", project_id=p) for p in projects],
            )
        conn.execute(
            insert(t.tariff).values(
                provider="openai",
                model="model-one",
                revision="v1",
                effective_from=now - timedelta(days=1),
                currency="USD",
                prices={"input": "1", "cache_read": "1", "cache_write": "1", "output": "1"},
            )
        )
    system = client.get(
        "/api/v1/usage/summary", params={"by": "model", "from": "2026-12-27", "to": "2026-12-27"}
    ).json()
    project_summary = client.get(
        f"/api/v1/projects/{first}/usage/summary",
        params={"by": "model", "from": "2026-12-27", "to": "2026-12-27"},
    ).json()
    with engine.connect() as conn:
        scope = resolve(conn, owner, None)
        result = cost_summary(conn, scope, CostSummaryArgs(days=1, by="model"), "UTC", now)
        one = cost_summary(conn, resolve(conn, owner, first), CostSummaryArgs(days=1, by="model"), "UTC", now)
    # Màn Cost của owner tính cả hệ thống; Ask Manager chỉ tính project người hỏi là thành viên (E6).
    shown = {row["key"]: _public_summary_row(row) for row in system["items"]}
    ours = {row[0]: row for row in result.rows}
    assert set(shown) == {"model-one", "model-two", "model-hidden", "ask-model"}
    assert set(ours) == {"model-one", "model-two", "ask-model", "total"}
    for name in ("model-one", "model-two"):
        assert ours[name][1:10] == shown[name][1:10] and json.loads(str(ours[name][10])) == shown[name][10]
    assert (shown["ask-model"][1], ours["ask-model"][1]) == (3, 2)
    assert (system["total"]["calls"], ours["total"][1], ours["total"][3]) == (6, 4, 34)
    total = _public_summary_row(project_summary["total"])
    assert one.rows[-1][1:10] == total[1:10] and json.loads(str(one.rows[-1][10])) == total[10]
    assert "Cost hidden" not in json.dumps(result.model_dump(), default=str)
    assert "model-hidden" not in json.dumps(result.model_dump(), default=str)


def test_cost_model_groups_keep_all_total_and_report_more(engine, owner, member_project, seed_gate):
    project = member_project("Many models")
    seeded = seed_gate(project)
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    with engine.begin() as conn:
        base = conn.execute(select(t.attempt).where(t.attempt.c.request_id == seeded.request_id)).first()
        assert base is not None
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.id == base.id)
            .values(executor="real", outcome="passed", ended_at=now)
        )
        for index in range(25):
            attempt_id = base.id if index == 0 else f"many-{index}"
            if index:
                conn.execute(
                    insert(t.attempt).values(
                        project_id=project,
                        id=attempt_id,
                        stage_run_id=base.stage_run_id,
                        request_id=base.request_id,
                        generation=index + 1,
                        policy_epoch=1,
                        executor="real",
                        outcome="passed",
                        ended_at=now,
                    )
                )
            conn.execute(
                insert(t.usage_record).values(
                    project_id=project,
                    id=f"many-call-{index}",
                    attempt_id=attempt_id,
                    provider="openai",
                    source_namespace="test",
                    provider_call_id=f"many-call-{index}",
                    payload={
                        "provider": "openai",
                        "source_namespace": "test",
                        "provider_call_id": f"many-call-{index}",
                        "model": f"model-{index}",
                        "input_total": 1,
                        "output_total": 1,
                        "observed_at": now.isoformat(),
                    },
                )
            )
    with engine.connect() as conn:
        result = cost_summary(
            conn, resolve(conn, owner, project), CostSummaryArgs(days=1, by="model"), "UTC", now
        )
    assert len(result.rows) == 20
    assert result.more is True
    assert result.rows[-1][0] == "total"
    assert result.rows[-1][1:4] == (25, 0, 50)


def test_cost_day_uses_policy_timezone_for_ask_calls(engine, owner, member_project):
    project = member_project("Day edge")
    before = datetime(2026, 12, 26, 16, 59, tzinfo=UTC)
    after = datetime(2026, 12, 26, 17, 1, tzinfo=UTC)
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_account).values(
                id="day-account", provider="openai", label="Fake", status="active", kind="api_key"
            )
        )
        for index, stamp in enumerate((before, after)):
            conn.execute(
                insert(t.ask_call).values(
                    id=f"day-call-{index}",
                    question_id=f"day-q-{index}",
                    actor_id=owner,
                    number=1,
                    generation=1,
                    account_id="day-account",
                    provider="openai",
                    model="day-model",
                    tier="cheap",
                    send_state="answered",
                    deadline_at=stamp,
                    sent_at=stamp,
                    status="settled",
                    reserved_tokens=100,
                    settled_at=stamp,
                    usage={
                        "provider": "openai",
                        "source_namespace": "ask",
                        "provider_call_id": f"day-call-{index}",
                        "model": "day-model",
                        "input_total": 1,
                        "output_total": 1,
                        "observed_at": stamp.isoformat(),
                    },
                )
            )
            conn.execute(insert(t.ask_call_project).values(call_id=f"day-call-{index}", project_id=project))
    with engine.connect() as conn:
        result = cost_summary(
            conn, resolve(conn, owner, project), CostSummaryArgs(days=1), "Asia/Ho_Chi_Minh", after
        )
    assert result.rows[-1][1] == 1


def test_accounts_status_reports_each_reason_and_hides_secret_looking_values(engine, owner):
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    secret_key = "fake" + "-key-" + "value"
    secret_path = "/tmp/" + "private" + "/account"
    secret_email = "user" + "@" + "example.invalid"
    rows = (
        dict(id="account-revoked", status="revoked", revoked_at=now),
        dict(id="account-disabled", enabled=False),
        dict(id="account-signin", needs_signin_at=now, needs_signin_code="code"),
        dict(id="account-rate", rate_limited_until=now + timedelta(hours=1)),
        dict(
            id="account-quota",
            quota_exhausted_at=now,
            quota_reset_at=now + timedelta(hours=1),
            next_try_at=now + timedelta(hours=1),
        ),
        dict(
            id="account-past-quota",
            quota_exhausted_at=now - timedelta(hours=2),
            quota_reset_at=now - timedelta(hours=1),
            next_try_at=now - timedelta(hours=1),
        ),
        dict(id="account-usable"),
    )
    with engine.begin() as conn:
        for row in rows:
            row_id = str(row["id"])
            label = secret_path + secret_email if row_id == "account-revoked" else "account-" + row_id
            conn.execute(
                insert(t.runtime_account).values(
                    provider="openai",
                    label=label,
                    kind="api_key",
                    identity_key=secret_key + row_id,
                    **({"status": "active"} | row),
                )
            )
    with engine.connect() as conn:
        result = accounts_status(conn, resolve(conn, owner, None), now)
    reasons = {row[0]: row[4] for row in result.rows}
    assert set(reasons.values()) == {
        "revoked",
        "account_disabled",
        "needs_signin",
        "rate_limited",
        "quota",
        None,
    }
    assert any(row[4] is None and row[5] == "available" for row in result.rows)
    result_json = json.dumps(result.model_dump(), default=str)
    assert secret_key not in result_json
    assert secret_path not in result_json
    assert secret_email not in result_json


def test_figure_tools_query_count_is_constant_and_read_only(engine, owner, member_project, seed_gate):
    project = member_project("Query count")
    seeded = seed_gate(project)
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    with engine.connect() as conn:
        base = conn.execute(select(t.attempt).where(t.attempt.c.request_id == seeded.request_id)).first()
        assert base is not None

    def seed(conn, indexes):
        for index in indexes:
            attempt_id = base.id if index == 0 else f"constant-{index}"
            if index:
                conn.execute(
                    insert(t.attempt).values(
                        project_id=project,
                        id=attempt_id,
                        stage_run_id=base.stage_run_id,
                        request_id=base.request_id,
                        generation=index + 1,
                        policy_epoch=1,
                        executor="real",
                        outcome="passed",
                        ended_at=now,
                    )
                )
            conn.execute(
                insert(t.usage_record).values(
                    project_id=project,
                    id=f"constant-call-{index}",
                    attempt_id=attempt_id,
                    provider="openai",
                    source_namespace="test",
                    provider_call_id=f"constant-call-{index}",
                    payload={
                        "provider": "openai",
                        "source_namespace": "test",
                        "provider_call_id": f"constant-call-{index}",
                        "model": "constant",
                        "input_total": 1,
                        "output_total": 1,
                        "observed_at": now.isoformat(),
                    },
                )
            )
            conn.execute(
                insert(t.runtime_account).values(
                    id=f"constant-account-{index}",
                    provider="openai",
                    label="Fake",
                    status="active",
                    kind="api_key",
                )
            )

    def count_calls(function, args):
        counts = 0

        def count(*_args):
            nonlocal counts
            counts += 1

        event.listen(engine, "before_cursor_execute", count)
        try:
            with engine.connect() as conn:
                conn.execute(text("SET TRANSACTION READ ONLY"))
                function(conn, *args)
        finally:
            event.remove(engine, "before_cursor_execute", count)
        return counts

    with engine.connect() as conn:
        scope = resolve(conn, owner, project)

    def counts():
        return (
            count_calls(fleet_stats, (scope, FleetStatsArgs(project_id=project), REGISTRY, now)),
            count_calls(cost_summary, (scope, CostSummaryArgs(days=1), "UTC", now)),
            count_calls(accounts_status, (scope, now)),
        )

    with engine.begin() as conn:
        seed(conn, range(2))
    few = counts()
    with engine.begin() as conn:
        seed(conn, range(2, 200))
    assert counts() == few
