def test_calls_match_summary_and_page(client, signed_in, member_project, make_project, seed_gate, engine):
    from sqlalchemy import insert, select

    from aegisflow.db import tables as t

    project = member_project("Calls")
    hidden = make_project("Hidden calls")
    seed_gate(project)
    with engine.begin() as conn:
        attempt = conn.scalar(select(t.attempt.c.id).where(t.attempt.c.project_id == project))
        for n in range(3):
            call = f"call-{n}"
            conn.execute(
                insert(t.usage_record).values(
                    project_id=project,
                    id=call,
                    attempt_id=attempt,
                    provider="fake",
                    source_namespace="test",
                    provider_call_id=call,
                    payload=dict(
                        provider="fake",
                        source_namespace="test",
                        provider_call_id=call,
                        observed_at="2026-01-01T00:00:00Z",
                        input_total=n + 1,
                        output_total=0,
                    ),
                )
            )
    base = f"/api/v1/projects/{project}/usage/calls"
    first = client.get(base, params={"by": "provider", "key": "fake", "limit": 2}).json()
    second = client.get(
        base, params={"by": "provider", "key": "fake", "limit": 2, "cursor": first["nextCursor"]}
    ).json()
    items = first["items"] + second["items"]
    assert len({x["recordId"] for x in items}) == 3
    summary = client.get(f"/api/v1/projects/{project}/usage/summary?by=provider").json()["items"][0]
    assert sum(x["input"] for x in items) == summary["input"]
    assert client.get(f"/api/v1/projects/{hidden}/usage/calls?by=provider&key=fake").status_code == 404


def test_calls_page_every_summary_row_and_reserve_dedup(
    client, signed_in, member_project, make_project, seed_gate, engine
):
    from datetime import UTC, datetime

    from sqlalchemy import insert, select, update

    from aegisflow.contracts.usage import UsageRecord
    from aegisflow.db import tables as t
    from aegisflow.usage.funds import CallScope, lock_funds
    from aegisflow.usage.policy import BudgetPolicy
    from aegisflow.usage.reserve import reserve, settle

    project = member_project("Call pages")
    other = make_project("Other pages")
    first = seed_gate(project)
    second = seed_gate(project)
    empty = seed_gate(project)
    foreign = seed_gate(other)
    with engine.begin() as conn:
        attempts = {}
        for seeded, cli in ((first, "claude"), (second, "codex"), (empty, None), (foreign, "claude")):
            row = conn.execute(select(t.attempt).where(t.attempt.c.request_id == seeded.request_id)).one()
            attempts[seeded.request_id] = row.id
            conn.execute(update(t.attempt).where(t.attempt.c.id == row.id).values(cli=cli, model="model"))

        def add_call(project_id, request_id, attempt_id, call_id, namespace, observed_at, input_total):
            conn.execute(
                insert(t.usage_record).values(
                    project_id=project_id,
                    id=f"record-{project_id[:6]}-{call_id}-{namespace}",
                    attempt_id=attempt_id,
                    provider="fake",
                    source_namespace=namespace,
                    provider_call_id=call_id,
                    payload=dict(
                        provider="fake",
                        source_namespace=namespace,
                        provider_call_id=call_id,
                        model="model",
                        observed_at=observed_at,
                        input_total=input_total,
                        output_total=1,
                    ),
                )
            )

        conn.execute(
            insert(t.reservation).values(
                project_id=project,
                id="empty-record-reservation",
                request_id=empty.request_id,
                attempt_id=attempts[empty.request_id],
                status="settled",
                reserved_tokens=1,
                spent_tokens=0,
                settled_at=datetime(2026, 1, 1, 17, tzinfo=UTC),
            )
        )

        add_call(
            project,
            first.request_id,
            attempts[first.request_id],
            "same",
            "project-a",
            "2026-01-01T17:00:00Z",
            3,
        )
        add_call(
            project,
            first.request_id,
            attempts[first.request_id],
            "tie",
            "project-a",
            "2026-01-01T16:59:59Z",
            4,
        )
        add_call(
            other,
            foreign.request_id,
            attempts[foreign.request_id],
            "same",
            "project-b",
            "2026-01-01T17:00:00Z",
            99,
        )

        policy = BudgetPolicy()
        scope = CallScope(
            project_id=project,
            request_id=second.request_id,
            call_key=attempts[second.request_id],
            call_limit=100,
        )
        funds = lock_funds(conn, scope, defaults=policy, now=datetime(2026, 1, 1, tzinfo=UTC))
        reserve(
            conn,
            "reserved-call",
            funds,
            10,
            project_id=project,
            request_id=second.request_id,
            attempt_id=attempts[second.request_id],
            now=datetime(2026, 1, 1, tzinfo=UTC),
        )
        receipt = UsageRecord(
            provider="fake",
            source_namespace="receipt",
            provider_call_id="reserved-call",
            model="model",
            input_total=6,
            output_total=2,
            observed_at=datetime(2026, 1, 1, 17, 0, tzinfo=UTC),
        )
        settle(conn, project, "reserved-call", (receipt,), final=False, now=datetime(2026, 1, 1, tzinfo=UTC))
        settle(conn, project, "reserved-call", (receipt,), final=True, now=datetime(2026, 1, 1, tzinfo=UTC))

    def assert_pages(base, by, key, expected):
        cursor = None
        items = []
        while True:
            params = {"by": by, "key": "" if key is None else key, "limit": 2}
            if cursor is not None:
                params["cursor"] = cursor
            response = client.get(base, params=params)
            assert response.status_code == 200
            data = response.json()
            items.extend(data["items"])
            if data["nextCursor"] is None:
                break
            cursor = data["nextCursor"]
        assert len({item["recordId"] or item["attemptId"] for item in items}) == len(items)
        assert [item["observedAt"] for item in items] == sorted(
            (item["observedAt"] for item in items), reverse=True
        )
        assert {key for item in items for key in item} <= {
            "source",
            "recordId",
            "projectId",
            "requestId",
            "requestKey",
            "taskKey",
            "stageId",
            "attemptId",
            "generation",
            "cli",
            "provider",
            "model",
            "observedAt",
            "input",
            "cacheRead",
            "cacheWrite",
            "output",
            "complete",
            "cost",
            "currency",
            "reservationStatus",
        }
        for field in ("input", "output"):
            if expected[field] is None:
                assert all(item[field] is None for item in items)
            else:
                assert sum(item[field] or 0 for item in items) == expected[field]
        assert len(items) == expected["calls"]

    project_groups = ("stage", "task", "request", "model", "day", "cli", "provider")
    for group in project_groups:
        summary = client.get(f"/api/v1/projects/{project}/usage/summary", params={"by": group}).json()
        assert summary["items"]
        for row in summary["items"]:
            assert_pages(
                f"/api/v1/projects/{project}/usage/calls",
                group,
                row["key"],
                row,
            )

    day = client.get(
        f"/api/v1/projects/{project}/usage/summary",
        params={"by": "day", "from": "2026-01-01", "to": "2026-01-01"},
    ).json()
    assert day["total"]["calls"] == 1
    next_day = client.get(
        f"/api/v1/projects/{project}/usage/summary",
        params={"by": "day", "from": "2026-01-02", "to": "2026-01-02"},
    ).json()
    assert next_day["total"]["calls"] == 2
    isolated = client.get(
        f"/api/v1/projects/{project}/usage/calls", params={"by": "provider", "key": "fake"}
    ).json()
    assert all(item["projectId"] == project for item in isolated["items"])
