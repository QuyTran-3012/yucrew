import json
from datetime import UTC, datetime

from sqlalchemy import insert, select, text

from aegisflow.ask_manager.access import resolve
from aegisflow.ask_manager.health_tools import system_status
from aegisflow.ask_manager.sources import unavailable
from aegisflow.db import tables as t


def test_status_matches_screen_read_only(
    client, signed_in, member_project, engine, owner, seed_gate, make_request
):
    project = member_project("Visible health")
    from pathlib import Path

    from aegisflow.orchestration.registry import load_registry

    gate = seed_gate(project)
    request = make_request(project, status="running")
    stage = load_registry(Path(__file__).resolve().parents[3]).workflows["small-change"].planning[0]
    now = datetime.now(UTC)
    from tests.api.test_portfolio import _usage

    with engine.begin() as conn:
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.request_id == gate.request_id)).first()
        assert attempt is not None
        conn.execute(
            insert(t.budget_policy).values(
                project_id=project,
                revision=1,
                day_tokens=100,
                alert_percent=80,
                actor_id=owner,
                reason="test",
            )
        )
        _usage(conn, project, attempt.id, now, 80, 0)
        conn.execute(insert(t.worker_heartbeat).values(worker_id="live", started_at=now, seen_at=now))
        conn.execute(insert(t.service_state).values(paused=True))
        for status in ("running", "queued"):
            conn.execute(
                insert(t.stage_run).values(
                    project_id=project,
                    request_id=request,
                    id=status,
                    stage_id=stage,
                    scope="request",
                    revision=1,
                    status=status,
                )
            )
    for selected in (project, None):
        response = client.get("/api/v1/system-health", params={"projectId": selected} if selected else {})
        assert response.status_code == 200
        with engine.connect() as conn:
            scope = resolve(conn, owner, selected)
            conn.commit()
            conn.execute(text("SET TRANSACTION READ ONLY"))
            now = datetime.fromisoformat(response.json()["checkedAt"].replace("Z", "+00:00"))
            result = system_status(conn, scope, client.app.state, now)
            assert result.sources and unavailable(conn, owner, result.sources) == ()
        actual = {row[0]: row for row in result.rows}
        assert actual["cost"][3] == "near_limit"
        assert actual["workflow"][3] == "paused"
        for group in response.json()["groups"]:
            row = actual[group["id"]]
            assert row[1:4] == (group["scope"], group["state"], group["reasonCode"])
            expected = dict(group["params"])
            if expected.get("projectId") == project:
                expected["projectId"] = "Visible health"
            for key, value in expected.items():
                if isinstance(value, str) and value.endswith("Z"):
                    expected[key] = value[:-1] + "+00:00"
            assert isinstance(row[4], str)
            assert json.loads(row[4]) == expected
        assert not result.more


def test_manager_scope_and_failure(
    client, signed_in, member_project, make_project, engine, owner, monkeypatch
):
    from aegisflow.api import system_health

    visible = member_project("Visible")
    hidden = make_project("Hidden")
    original = system_health.GROUPS

    def fail(*args):
        raise RuntimeError("private failure")

    monkeypatch.setattr(
        system_health, "GROUPS", ((original[1][0], "projects", original[1][2], fail), *original[2:])
    )
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id="manager-test", kind="manager", name="Manager"))
        conn.execute(insert(t.project_member).values(project_id=visible, actor_id="manager-test"))
    with engine.connect() as conn:
        scope = resolve(conn, "manager-test", visible)
    with engine.connect() as conn:
        result = system_status(conn, scope, client.app.state, datetime.now(UTC))
        assert result.sources and unavailable(conn, "manager-test", result.sources) == ()
    assert all(row[1] == "projects" for row in result.rows)
    assert next(row for row in result.rows if row[0] == "approvals")[2:4] == ("no_data", "source_unavailable")
    assert len(result.rows) > 1
    assert hidden not in str(result.rows) and "Hidden" not in str(result.rows)


def test_query_count_does_not_grow_with_requests(client, member_project, make_request, engine, owner):
    from sqlalchemy import event

    project = member_project("Counted")
    for _ in range(2):
        make_request(project)
    with engine.connect() as conn:
        scope = resolve(conn, owner, project)
    counts = []
    now = datetime.now(UTC)

    def count(conn, cursor, statement, parameters, context, executemany):
        counts[-1] += 1

    event.listen(engine, "before_cursor_execute", count)
    try:
        for amount in (2, 50):
            if amount == 50:
                event.remove(engine, "before_cursor_execute", count)
                for _ in range(48):
                    make_request(project)
                event.listen(engine, "before_cursor_execute", count)
            with engine.connect() as conn:
                counts.append(0)
                result = system_status(conn, scope, client.app.state, now)
                assert result.rows
        assert counts[0] == counts[1]
    finally:
        event.remove(engine, "before_cursor_execute", count)


def test_manager_counts_only_member_project(client, member_project, make_project, seed_gate, engine):
    visible = member_project("Member project")
    hidden = make_project("Private project")
    seed_gate(visible)
    for _ in range(3):
        seed_gate(hidden)
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id="scoped-manager", kind="manager", name="Manager"))
        conn.execute(insert(t.project_member).values(project_id=visible, actor_id="scoped-manager"))
    with engine.connect() as conn:
        scope = resolve(conn, "scoped-manager", None)
        result = system_status(conn, scope, client.app.state)
        assert unavailable(conn, "scoped-manager", result.sources) == ()
    approval = next(row for row in result.rows if row[0] == "approvals")
    assert isinstance(approval[4], str)
    assert json.loads(approval[4])["count"] == 1
    assert all(row[1] == "projects" for row in result.rows)
    assert hidden not in str(result) and "Private project" not in str(result)


def test_secret_in_details_is_masked(client, member_project, engine, owner, monkeypatch):
    from aegisflow.api import system_health

    project = member_project("Masked")
    first = system_health.GROUPS[0]

    def leaky(*args):
        return "attention", "leaky", {"note": "sk-" + "a" * 48}

    monkeypatch.setattr(system_health, "GROUPS", ((first[0], "projects", first[2], leaky),))
    with engine.connect() as conn:
        result = system_status(conn, resolve(conn, owner, project), client.app.state)
    assert result.rows[0][3] == "leaky"
    assert "aaaa" not in str(result)
