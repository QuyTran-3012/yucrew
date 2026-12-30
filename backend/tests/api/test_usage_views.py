import pytest


def test_empty_usage_summary(client, signed_in, member_project):
    project = member_project("Usage")
    response = client.get(f"/api/v1/projects/{project}/usage/summary?by=stage")
    assert response.status_code == 200
    assert response.json()["total"]["calls"] == 0


def test_groupings_missing_and_project_isolation(
    client, signed_in, member_project, make_project, seed_gate, engine
):
    from sqlalchemy import insert, select, update

    from aegisflow.db import tables as t

    project = member_project("Usage rows")
    other = make_project("Hidden")
    seed_gate(project)
    seed_gate(other)
    with engine.begin() as conn:
        for index, project_id in enumerate((project, other)):
            attempt = conn.execute(select(t.attempt).where(t.attempt.c.project_id == project_id)).first()
            conn.execute(
                update(t.attempt).where(t.attempt.c.project_id == project_id).values(error_kind="timeout")
            )
            conn.execute(update(t.stage_run).where(t.stage_run.c.project_id == project_id).values(run_no=2))
            for number, values in enumerate((dict(input_total=10, output_total=5), dict(input_total=3))):
                call = f"call-{index}-{number}"
                conn.execute(
                    insert(t.usage_record).values(
                        project_id=project_id,
                        id=call,
                        attempt_id=attempt.id,
                        provider="provider",
                        source_namespace="source",
                        provider_call_id=call,
                        payload=dict(
                            provider="provider",
                            source_namespace="source",
                            provider_call_id=call,
                            model="m",
                            observed_at="2026-01-01T00:00:00Z",
                            **values,
                        ),
                    )
                )
    totals = []
    for group in ("stage", "task", "request", "model", "day"):
        response = client.get(f"/api/v1/projects/{project}/usage/summary?by={group}")
        assert response.status_code == 200
        total = response.json()["total"]
        totals.append(total)
        assert total["calls"] == 2
        assert total["missingCalls"] == 1
        assert total["spent"] == 18
        assert total["failedTokens"] == total["repairTokens"] == 18
        assert total["unpricedCalls"] == 2
    assert all(total == totals[0] for total in totals)
    dated = client.get(f"/api/v1/projects/{project}/usage/summary?by=day&from=2026-01-01&to=2026-01-01")
    assert dated.json()["total"]["calls"] == 2
    outside = client.get(f"/api/v1/projects/{project}/usage/summary?by=day&from=2026-01-02")
    assert outside.json()["total"]["calls"] == 0
    assert client.get(f"/api/v1/projects/{other}/usage/summary?by=stage").status_code == 404


def test_validation_and_budget_access(client, signed_in, member_project, make_project, seed_gate):
    project = member_project("Visible")
    hidden = make_project("Hidden")
    base = f"/api/v1/projects/{project}"
    for query in ("by=bad", "by=day&from=invalid", "by=day&from=2026-02-01&to=2026-01-01"):
        response = client.get(f"{base}/usage/summary?{query}")
        assert response.status_code == 422
        assert response.json()["code"]
    assert client.get(f"{base}/budget").status_code == 200
    assert client.get(f"{base}/budget?requestId=absent").status_code == 404
    assert client.get(f"/api/v1/projects/{hidden}/budget").status_code == 404
    foreign = seed_gate(hidden)
    assert client.get(f"{base}/budget?requestId={foreign.request_id}").status_code == 404


def test_currency_and_constant_queries(client, signed_in, member_project, seed_gate, engine):
    from datetime import UTC, datetime

    from sqlalchemy import event, insert, select

    from aegisflow.db import tables as t

    project = member_project("Costs")
    seed_gate(project)
    with engine.begin() as conn:
        attempt = conn.scalar(select(t.attempt.c.id).where(t.attempt.c.project_id == project))
        for index, currency in enumerate(("USD", "EUR")):
            provider = f"provider-{index}"
            conn.execute(
                insert(t.tariff).values(
                    provider=provider,
                    model="m",
                    revision="v1",
                    effective_from=datetime(2025, 1, 1, tzinfo=UTC),
                    currency=currency,
                    prices=dict(input="1", cache_read="1", cache_write="1", output="1"),
                )
            )
            call = f"priced-{index}"
            conn.execute(
                insert(t.usage_record).values(
                    project_id=project,
                    id=call,
                    attempt_id=attempt,
                    provider=provider,
                    source_namespace="source",
                    provider_call_id=call,
                    payload=dict(
                        provider=provider,
                        source_namespace="source",
                        provider_call_id=call,
                        model="m",
                        observed_at="2026-01-01T00:00:00Z",
                        input_total=10,
                        output_total=5,
                    ),
                )
            )
    counts = []

    def count(*args):
        counts[-1] += 1

    event.listen(engine, "before_cursor_execute", count)
    try:
        counts.append(0)
        response = client.get(f"/api/v1/projects/{project}/usage/summary?by=model")
        assert response.json()["total"]["cost"] == {"USD": "0.000015", "EUR": "0.000015"}
        with engine.begin() as conn:
            for index in range(12):
                call = f"extra-{index}"
                conn.execute(
                    insert(t.usage_record).values(
                        project_id=project,
                        id=call,
                        attempt_id=attempt,
                        provider="provider-0",
                        source_namespace="source",
                        provider_call_id=call,
                        payload=dict(provider="provider-0", source_namespace="source", provider_call_id=call),
                    )
                )
        counts.append(0)
        assert client.get(f"/api/v1/projects/{project}/usage/summary?by=model").status_code == 200
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert counts[0] - 12 == counts[1]


def test_missing_receipt_and_budget_funds(client, signed_in, member_project, seed_gate, engine, owner, app):
    from datetime import UTC, datetime
    from zoneinfo import ZoneInfo

    from sqlalchemy import insert, select, update

    from aegisflow.api.security import require_actor
    from aegisflow.api.sessions import Actor
    from aegisflow.db import tables as t
    from tests.usage import fund, reservation

    project = member_project("Funds")
    seeded = seed_gate(project)
    today = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date().isoformat()
    with engine.begin() as conn:
        attempt = conn.scalar(select(t.attempt.c.id).where(t.attempt.c.project_id == project))
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.project_id == project)
            .values(ended_at=datetime.now(UTC), holds_write=False)
        )
        global_fund = fund(None, id="global", period=today, limit_tokens=100, spent_tokens=20, held_tokens=10)
        local_fund = fund(
            project,
            id="day",
            scope="project_day",
            period=today,
            limit_tokens=50,
            spent_tokens=5,
            held_tokens=10,
        )
        request_fund = fund(project, id="request", scope_key=seeded.request_id, held_tokens=10)
        for row in (global_fund, local_fund, request_fund):
            conn.execute(insert(t.budget_fund).values(**row))
        conn.execute(
            insert(t.reservation).values(
                **reservation(
                    project,
                    attempt_id=attempt,
                    request_id=seeded.request_id,
                    status="pending",
                    pending_since=datetime.now(UTC),
                )
            )
        )
        for row in (global_fund, local_fund, request_fund):
            conn.execute(
                insert(t.reservation_fund).values(
                    project_id=project, reservation_id="reservation", fund_id=row["id"], held_tokens=10
                )
            )
    base = f"/api/v1/projects/{project}"
    total = client.get(f"{base}/usage/summary?by=stage").json()["total"]
    assert total["calls"] == total["missingCalls"] == total["unpricedCalls"] == 1
    assert total["spent"] is None
    funds = client.get(f"{base}/budget?requestId={seeded.request_id}").json()["funds"]
    assert {f["scope"] for f in funds} == {"global_day", "project_day", "request"}
    assert all(f["pending"] == 10 for f in funds)
    assert next(f for f in funds if f["scope"] == "project_day")["available"] == 35
    assert next(f for f in funds if f["scope"] == "request")["available"] is None
    app.dependency_overrides[require_actor] = lambda: Actor(id=owner, kind="manager")
    try:
        funds = client.get(f"{base}/budget").json()["funds"]
        assert {f["scope"] for f in funds} == {"project_day"}
    finally:
        app.dependency_overrides.clear()


def test_inaccessible_project_precedes_query_validation(client, signed_in, make_project):
    project = make_project("Hidden")
    response = client.get(f"/api/v1/projects/{project}/usage/summary?by=unknown")
    assert response.status_code == 404


def test_day_is_local_and_small_costs_are_plain_decimals(
    client, signed_in, member_project, seed_gate, engine
):
    from datetime import UTC, datetime

    from sqlalchemy import insert, select

    from aegisflow.db import tables as t

    project = member_project("Midnight")
    seed_gate(project)
    with engine.begin() as conn:
        attempt = conn.scalar(select(t.attempt.c.id).where(t.attempt.c.project_id == project))
        conn.execute(
            insert(t.tariff).values(
                provider="midnight",
                model="m",
                revision="v1",
                effective_from=datetime(2025, 1, 1, tzinfo=UTC),
                currency="USD",
                prices=dict(input="0.1", cache_read="0.1", cache_write="0.1", output="0.1"),
            )
        )
        # 17:00 UTC là 0 giờ hôm sau ở Việt Nam.
        for call, at in (("before", "2026-01-01T16:59:59Z"), ("after", "2026-01-01T17:00:00Z")):
            identity = dict(provider="midnight", source_namespace="source", provider_call_id=call)
            payload = dict(identity, model="m", observed_at=at, input_total=1, output_total=0)
            conn.execute(
                insert(t.usage_record).values(
                    project_id=project, id=call, attempt_id=attempt, payload=payload, **identity
                )
            )
    items = client.get(f"/api/v1/projects/{project}/usage/summary?by=day").json()["items"]
    assert [(i["key"], i["calls"]) for i in items] == [("2026-01-01", 1), ("2026-01-02", 1)]
    assert items[0]["cost"] == {"USD": "0.0000001"}


def test_summary_uses_configured_timezone(client, signed_in, member_project, seed_gate, engine):
    from sqlalchemy import insert, select

    from aegisflow.db import tables as t
    from aegisflow.usage.policy import BudgetPolicy

    project = member_project("Timezone")
    seed_gate(project)
    with engine.begin() as conn:
        attempt = conn.scalar(select(t.attempt.c.id).where(t.attempt.c.project_id == project))
        conn.execute(
            insert(t.usage_record).values(
                project_id=project,
                id="timezone-call",
                attempt_id=attempt,
                provider="fake",
                source_namespace="test",
                provider_call_id="timezone-call",
                payload=dict(
                    provider="fake",
                    source_namespace="test",
                    provider_call_id="timezone-call",
                    observed_at="2026-01-01T01:00:00Z",
                    input_total=1,
                ),
            )
        )
    client.app.state.budget_policy = BudgetPolicy(timezone="America/Los_Angeles")
    response = client.get(f"/api/v1/projects/{project}/usage/summary?by=day")
    assert response.status_code == 200
    assert response.json()["items"][0]["key"] == "2025-12-31"


def test_empty_and_unknown_token_totals():
    from types import SimpleNamespace

    from aegisflow.api.usage_views import _row

    empty = _row(None, None, [], [])
    assert (empty.spent, empty.input, empty.cacheRead, empty.cacheWrite, empty.output) == (0, 0, 0, 0, 0)
    assert (empty.failedTokens, empty.repairTokens) == (0, 0)
    row = SimpleNamespace(error_kind=None, run_no=1)
    unknown = _row(None, None, [(row, None)], [])
    assert unknown.spent is None
    assert (unknown.failedTokens, unknown.repairTokens) == (0, 0)


def test_budget_time_defaults_override_and_isolation(
    client, signed_in, member_project, make_project, seed_gate, engine, app
):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import select, update

    from aegisflow.db import tables as t

    project = member_project("Time")
    seeded = seed_gate(project)
    foreign = seed_gate(make_project("Other time"))
    with engine.begin() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == seeded.request_id)).first()
        default = app.state.registry.workflows[row.workflow].budget
        end = datetime.now(UTC)
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.request_id == seeded.request_id)
            .values(started_at=end - timedelta(seconds=125), ended_at=end)
        )
    base = f"/api/v1/projects/{project}/budget"
    assert client.get(base).json()["time"] is None
    assert client.get(f"{base}?requestId={seeded.request_id}").json()["time"] == {
        "limitMinutes": default.max_minutes if default else None,
        "usedMinutes": 2,
    }
    with engine.begin() as conn:
        conn.execute(update(t.request).where(t.request.c.id == seeded.request_id).values(budget_minutes=1234))
    assert client.get(f"{base}?requestId={seeded.request_id}").json()["time"]["limitMinutes"] == 1234
    assert client.get(f"{base}?requestId={foreign.request_id}").status_code == 404


def test_cli_provider_and_global_summary(client, signed_in, member_project, seed_gate, engine, app, owner):
    from sqlalchemy import insert, select

    from aegisflow.api.security import require_actor
    from aegisflow.api.sessions import Actor
    from aegisflow.db import tables as t

    project = member_project("Grouping")
    seed_gate(project)
    with engine.begin() as conn:
        attempt = conn.scalar(select(t.attempt.c.id).where(t.attempt.c.project_id == project))
        conn.execute(
            insert(t.usage_record).values(
                project_id=project,
                id="group-call",
                attempt_id=attempt,
                provider="fake",
                source_namespace="source",
                provider_call_id="group-call",
                payload=dict(
                    provider="fake", source_namespace="source", provider_call_id="group-call", input_total=3
                ),
            )
        )
    for group, key in (("cli", None), ("provider", "fake")):
        data = client.get(f"/api/v1/projects/{project}/usage/summary", params={"by": group}).json()
        assert data["items"][0]["key"] == key
        assert data["total"]["spent"] == 3
        assert data["timezone"] == app.state.budget_policy.timezone
    app.dependency_overrides[require_actor] = lambda: Actor(id=owner, kind="manager")
    try:
        assert client.get("/api/v1/usage/summary?by=project").status_code == 404
    finally:
        app.dependency_overrides.clear()
    data = client.get("/api/v1/usage/summary?by=project").json()
    assert any(row["key"] == project and row["calls"] == 1 for row in data["items"])


@pytest.mark.parametrize("scope", ["project", "global"])
def test_usage_summary_every_grouping_has_one_ledger_total(
    client, signed_in, member_project, seed_gate, make_project, engine, app, owner, scope
):
    from datetime import UTC, datetime

    from sqlalchemy import insert, select, update

    from aegisflow.api.security import require_actor
    from aegisflow.api.sessions import Actor
    from aegisflow.db import tables as t

    first = member_project("Summary one")
    second = make_project("Summary two")
    first_a = seed_gate(first)
    first_b = seed_gate(first)
    second_a = seed_gate(second)
    second_missing = seed_gate(second)
    with engine.begin() as conn:
        attempts = {}
        for seeded, cli, model, failed in (
            (first_a, "claude", "model-a", False),
            (first_b, "codex", "model-b", True),
            (second_a, None, None, False),
            (second_missing, None, None, False),
        ):
            attempt = conn.execute(select(t.attempt).where(t.attempt.c.request_id == seeded.request_id)).one()
            attempts[seeded.request_id] = attempt.id
            conn.execute(
                update(t.attempt)
                .where(t.attempt.c.id == attempt.id)
                .values(cli=cli, model=model, error_kind="timeout" if failed else None)
            )
        conn.execute(
            insert(t.tariff),
            [
                dict(
                    provider="provider-a",
                    model="model-a",
                    revision="v1",
                    effective_from=datetime(2025, 1, 1, tzinfo=UTC),
                    currency="USD",
                    prices=dict(input="1", cache_read="1", cache_write="1", output="1"),
                ),
                dict(
                    provider="provider-b",
                    model="model-b",
                    revision="v1",
                    effective_from=datetime(2025, 1, 1, tzinfo=UTC),
                    currency="EUR",
                    prices=dict(input="1", cache_read="1", cache_write="1", output="1"),
                ),
            ],
        )
        seeded_calls = (
            (first, first_a.request_id, "provider-a", "source-a", "call-a", "model-a", 10, 2),
            (first, first_b.request_id, "provider-b", "source-b", "call-b", "model-b", 5, 3),
            (second, second_a.request_id, "provider-unpriced", "source-c", "call-c", None, 7, 1),
        )
        for (
            project,
            request_id,
            provider,
            namespace,
            call_id,
            model,
            input_total,
            output_total,
        ) in seeded_calls:
            conn.execute(
                insert(t.usage_record).values(
                    project_id=project,
                    id=call_id,
                    attempt_id=attempts[request_id],
                    provider=provider,
                    source_namespace=namespace,
                    provider_call_id=call_id,
                    payload=dict(
                        provider=provider,
                        source_namespace=namespace,
                        provider_call_id=call_id,
                        model=model,
                        observed_at="2026-01-01T00:00:00Z",
                        input_total=input_total,
                        output_total=output_total,
                    ),
                )
            )
        conn.execute(
            insert(t.reservation).values(
                project_id=second,
                id="missing-record-reservation",
                request_id=second_missing.request_id,
                attempt_id=attempts[second_missing.request_id],
                status="settled",
                reserved_tokens=1,
                spent_tokens=0,
                settled_at=datetime(2026, 1, 1, tzinfo=UTC),
            )
        )

    project_total = {
        "key": None,
        "label": None,
        "calls": 2,
        "missingCalls": 0,
        "spent": 20,
        "input": 15,
        "cacheRead": None,
        "cacheWrite": None,
        "output": 5,
        "failedTokens": 8,
        "repairTokens": 0,
        "cost": {"EUR": "0.000008", "USD": "0.000012"},
        "unpricedCalls": 0,
    }
    global_total = {
        "key": None,
        "label": None,
        "calls": 4,
        "missingCalls": 1,
        "spent": 28,
        "input": 22,
        "cacheRead": None,
        "cacheWrite": None,
        "output": 6,
        "failedTokens": 8,
        "repairTokens": 0,
        "cost": {"EUR": "0.000008", "USD": "0.000012"},
        "unpricedCalls": 2,
    }
    groups = (
        ("stage", "task", "request", "model", "day", "cli", "provider")
        if scope == "project"
        else ("project", "cli", "provider", "model", "day")
    )
    headers = {}
    if scope == "global":
        app.dependency_overrides[require_actor] = lambda: Actor(id=owner, kind="owner")
    try:
        for group in groups:
            url = "/api/v1/usage/summary" if scope == "global" else f"/api/v1/projects/{first}/usage/summary"
            response = client.get(url, params={"by": group})
            assert response.status_code == 200
            data = response.json()
            total = project_total if scope == "project" else global_total
            assert data["total"] == total
            assert data["timezone"] == app.state.budget_policy.timezone
            headers[group] = data
    finally:
        app.dependency_overrides.clear()
    for data in headers.values():
        rows = data["items"]
        total = project_total if scope == "project" else global_total
        assert sum(row["calls"] for row in rows) == total["calls"]
        assert sum(row["unpricedCalls"] for row in rows) == total["unpricedCalls"]
        assert sum(row["input"] or 0 for row in rows) == total["input"]
        assert sum(row["output"] or 0 for row in rows) == total["output"]
        assert sum(row["spent"] or 0 for row in rows) == total["spent"]
        assert sum(row["missingCalls"] for row in rows) == total["missingCalls"]
        assert all("USD" not in row["cost"] or row["cost"]["USD"] != "0" for row in rows)


def test_budget_reads_active_limits_without_creating_funds(client, signed_in, member_project, engine, owner):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import func, select

    from aegisflow.db import tables as t
    from aegisflow.usage.policy_rows import change_limit

    p = member_project("Active limits")
    with engine.begin() as conn:
        change_limit(
            conn,
            client.app.state.budget_policy,
            project_id=p,
            day_tokens=321,
            alert_percent=30,
            reason="Kiểm thử",
            expected_revision=0,
            actor_id=owner,
            now=datetime.now(UTC) - timedelta(days=1),
        )
        before = conn.scalar(select(func.count()).select_from(t.budget_fund))
    response = client.get(f"/api/v1/projects/{p}/budget")
    assert response.status_code == 200
    fund = next(f for f in response.json()["funds"] if f["scope"] == "project_day")
    assert (fund["limit"], fund["available"], fund["spent"], fund["held"]) == (321, 321, 0, 0)
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.budget_fund)) == before


def test_merged_summary_lifetime_range_and_scope(
    client, signed_in, member_project, make_project, seed_gate, engine
):
    from sqlalchemy import insert, select, update

    from aegisflow.db import tables as t

    project = member_project("Merged usage")
    hidden = make_project("Other merged usage")
    first, second, outside, closed, unmerged = (seed_gate(project) for _ in range(5))
    foreign = seed_gate(hidden)
    with engine.begin() as conn:
        for item, status, stamp in (
            (first, "merged", "2026-01-01T17:00:00Z"),
            (second, "merged", "2026-01-02T12:00:00Z"),
            (outside, "merged", "2026-01-01T16:59:59Z"),
            (closed, "cancelled", "2026-01-02T00:00:00Z"),
            (unmerged, "running", "2026-01-02T00:00:00Z"),
            (foreign, "merged", "2026-01-02T00:00:00Z"),
        ):
            conn.execute(
                update(t.request)
                .where(t.request.c.id == item.request_id)
                .values(status=status, merge={"state": "merged", "checkedAt": stamp})
            )
        for index, (item, stamp, numbers) in enumerate(
            (
                (first, "2025-12-01T00:00:00Z", {"input_total": 10, "output_total": 2}),
                (first, "2026-01-03T00:00:00Z", {"input_total": 5, "output_total": 0}),
                (first, "2026-01-02T00:00:00Z", {}),
                (second, "2026-01-02T00:00:00Z", {}),
                (outside, "2026-01-02T00:00:00Z", {"input_total": 100}),
                (closed, "2026-01-02T00:00:00Z", {"input_total": 100}),
                (unmerged, "2026-01-02T00:00:00Z", {"input_total": 100}),
            )
        ):
            attempt = conn.scalar(select(t.attempt.c.id).where(t.attempt.c.request_id == item.request_id))
            conn.execute(update(t.attempt).where(t.attempt.c.id == attempt).values(error_kind="timeout"))
            conn.execute(
                update(t.stage_run).where(t.stage_run.c.request_id == item.request_id).values(run_no=2)
            )
            identity = dict(provider="fake", source_namespace="test", provider_call_id=f"merge-{index}")
            conn.execute(
                insert(t.usage_record).values(
                    project_id=project,
                    id=f"merge-{index}",
                    attempt_id=attempt,
                    payload=dict(identity, observed_at=stamp, **numbers),
                    **identity,
                )
            )
    base = f"/api/v1/projects/{project}/usage/summary?by=day"
    expected = {"requests": 2, "tokens": 17, "perRequest": 8, "missingCalls": 2}
    assert client.get(base + "&from=2026-01-02&to=2026-01-02").json()["merged"] == expected
    assert client.get(base + "&from=2026-01-03").json()["merged"] == {
        "requests": 0,
        "tokens": None,
        "perRequest": None,
        "missingCalls": 0,
    }
    assert client.get(base).json()["merged"]["requests"] == 3
    assert client.get(f"/api/v1/projects/{hidden}/usage/summary?by=day").status_code == 404
    assert client.get("/api/v1/usage/summary?by=day&from=2026-01-02&to=2026-01-02").json()["merged"] == {
        "requests": 2,
        "tokens": 17,
        "perRequest": 8,
        "missingCalls": 2,
    }
    with engine.begin() as conn:
        conn.execute(
            update(t.request)
            .where(t.request.c.id == first.request_id)
            .values(merge={"state": "merged", "checkedAt": "2026-01-04T00:00:00Z"})
        )
    assert client.get(base + "&from=2026-01-02&to=2026-01-02").json()["merged"] == {
        "requests": 1,
        "tokens": None,
        "perRequest": None,
        "missingCalls": 1,
    }


def test_merged_summary_uses_settled_tokens_without_receipt(
    client, signed_in, member_project, seed_gate, engine
):
    from datetime import UTC, datetime

    from sqlalchemy import insert, select, update

    from aegisflow.db import tables as t

    project = member_project("Settled merge")
    item = seed_gate(project)
    with engine.begin() as conn:
        conn.execute(
            update(t.request)
            .where(t.request.c.id == item.request_id)
            .values(status="merged", merge={"state": "merged", "checkedAt": "2026-01-02T00:00:00Z"})
        )
        attempt = conn.scalar(select(t.attempt.c.id).where(t.attempt.c.request_id == item.request_id))
        now = datetime(2026, 1, 2, tzinfo=UTC)
        conn.execute(update(t.attempt).where(t.attempt.c.id == attempt).values(ended_at=now))
        conn.execute(
            insert(t.reservation).values(
                project_id=project,
                id="merge-settled",
                request_id=item.request_id,
                attempt_id=attempt,
                status="settled",
                reserved_tokens=10,
                spent_tokens=7,
                settled_at=now,
            )
        )
    data = client.get(f"/api/v1/projects/{project}/usage/summary?by=day").json()
    assert data["merged"] == {"requests": 1, "tokens": 7, "perRequest": 7, "missingCalls": 0}
    assert data["total"]["spent"] is None
