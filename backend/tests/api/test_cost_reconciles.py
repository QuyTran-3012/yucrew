from datetime import UTC, datetime

import pytest
from sqlalchemy import insert, select, update

from aegisflow.db import tables as t
from tests.api.conftest import *  # noqa: F403


@pytest.mark.parametrize("group", ["project", "stage", "task", "request", "cli", "provider", "model", "day"])
def test_cost_groups_reconcile_to_usage_ledger_and_calls(
    client, signed_in, member_project, make_project, seed_gate, engine, owner, app, group
):
    from aegisflow.api.security import require_actor
    from aegisflow.api.sessions import Actor

    projects = (member_project("Cost ledger one"), make_project("Cost ledger two"))
    with engine.begin() as conn:
        conn.execute(insert(t.project_member).values(project_id=projects[1], actor_id=owner))
        for project in projects:
            seeded = (seed_gate(project), seed_gate(project), seed_gate(project))
            for index, item in enumerate(seeded):
                attempt = conn.execute(
                    select(t.attempt).where(t.attempt.c.request_id == item.request_id)
                ).one()
                cli = "claude" if index in (0, 2) else "codex"
                conn.execute(
                    update(t.attempt).where(t.attempt.c.id == attempt.id).values(cli=cli, model=None)
                )
                if index == 2 and project == projects[0]:
                    conn.execute(
                        insert(t.reservation).values(
                            project_id=project,
                            id=f"missing-{attempt.id}",
                            request_id=item.request_id,
                            attempt_id=attempt.id,
                            status="settled",
                            reserved_tokens=1,
                            spent_tokens=0,
                            settled_at=datetime(2026, 1, 1, tzinfo=UTC),
                        )
                    )
                    continue
                provider_call_id = f"call-{index}-{project}"
                if index == 2:
                    continue
                model = None if index == 1 else "model-x"
                payload = {
                    "provider": "provider-x",
                    "source_namespace": "source",
                    "provider_call_id": provider_call_id,
                    "model": model,
                    "observed_at": "2026-01-01T12:00:00Z",
                    "input_total": 11,
                    "output_total": 7,
                }
                conn.execute(
                    insert(t.usage_record).values(
                        project_id=project,
                        id=f"record-{attempt.id}",
                        attempt_id=attempt.id,
                        provider="provider-x",
                        source_namespace="source",
                        provider_call_id=provider_call_id,
                        payload=payload,
                    )
                )

    with engine.connect() as conn:
        ledger = conn.execute(select(t.usage_record.c.project_id, t.usage_record.c.payload)).all()
    expected_tokens = sum(
        row.payload.get("input_total", 0) + row.payload.get("output_total", 0) for row in ledger
    )
    app.dependency_overrides[require_actor] = lambda: Actor(id=owner, kind="owner")
    try:
        own_url, all_url = f"/api/v1/projects/{projects[0]}/usage/summary", "/api/v1/usage/summary"
        urls = {
            "project": (all_url,),
            "stage": (own_url,),
            "task": (own_url,),
            "request": (own_url,),
        }.get(group, (own_url, all_url))
        for url in urls:
            response = client.get(url, params={"by": group})
            assert response.status_code == 200
            data = response.json()
            rows = data["items"]
            missing_count = 1
            expected_calls = (
                len(ledger) // 2 + missing_count if "/projects/" in url else len(ledger) + missing_count
            )
            expected_spent = expected_tokens // 2 if "/projects/" in url else expected_tokens
            assert data["total"]["calls"] == expected_calls
            assert data["total"]["spent"] == expected_spent
            assert sum(row["calls"] for row in rows) == data["total"]["calls"]
            assert sum(row["spent"] or 0 for row in rows) == data["total"]["spent"]
            for row in rows:
                if group == "project":
                    own = client.get(f"/api/v1/projects/{row['key']}/usage/summary?by=cli").json()
                    assert row["spent"] == own["total"]["spent"]
                    assert row["calls"] == own["total"]["calls"]
                    by_cli_calls = []
                    for cli_row in own["items"]:
                        result = client.get(
                            f"/api/v1/projects/{row['key']}/usage/calls",
                            params={"by": "cli", "key": cli_row["key"] or ""},
                        )
                        assert result.status_code == 200
                        by_cli_calls.extend(result.json()["items"])
                    assert len(by_cli_calls) == row["calls"]
                    assert (
                        sum((item["input"] or 0) + (item["output"] or 0) for item in by_cli_calls)
                        == row["spent"]
                    )
                    continue
                scope = (
                    (row["key"],)
                    if group == "project"
                    else ((projects[0],) if "/projects/" in url else projects)
                )
                calls = []
                for project in scope:
                    params = {"by": group, "key": row["key"] or ""}
                    result = client.get(f"/api/v1/projects/{project}/usage/calls", params=params)
                    assert result.status_code == 200, result.json().get("code")
                    page = result.json()["items"]
                    assert all(call["projectId"] == project for call in page)
                    calls.extend(page)
                assert len(calls) == row["calls"]
                assert sum((call["input"] or 0) + (call["output"] or 0) for call in calls) == (
                    row["spent"] or 0
                )
    finally:
        app.dependency_overrides.clear()
