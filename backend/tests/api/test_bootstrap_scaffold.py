import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select, update

from aegisflow.api.security import require_actor
from aegisflow.api.sessions import Actor
from aegisflow.db import tables as t
from tests.api.test_bootstrap_link import SHA, URL, count, finished, link  # noqa: F401
from tests.api.test_requests import versioned as versioned
from tests.context.test_agent_versions import product as product


@pytest.fixture
def project(client, signed_in, finished, bind_repository):  # noqa: F811
    identifier = link(client, signed_in, finished, name="Demo\n app").json()["value"]["projectId"]
    bind_repository(identifier, remote_sha=SHA)
    return identifier


def start(client, headers, project, key="start"):
    return client.post(
        f"/api/v1/projects/{project}/bootstrap/scaffold", headers=headers | {"Idempotency-Key": key}
    )


def test_start_creates_one_linked_request(client, signed_in, project, finished, engine):  # noqa: F811
    assert client.get(URL + finished).json()["requestId"] is None
    first = start(client, signed_in, project)
    assert first.status_code == 201
    value = first.json()["value"]
    assert start(client, signed_in, project).json() == first.json()
    assert start(client, signed_in, project, "second").json()["reasons"] == ["already_started"]
    with engine.connect() as conn:
        row = conn.execute(select(t.request)).one()
        assert conn.scalar(select(t.bootstrap_link.c.request_id)) == row.id == value["requestId"]
        assert conn.scalar(select(t.outbox.c.payload)) == {"request_id": row.id}
    assert (row.key, row.title, row.workflow, row.status, row.draft) == (
        value["key"],
        "Scaffold: Demo app",
        "scaffold",
        "planning",
        False,
    )
    assert (row.touches_ui, row.touches_backend, row.has_approved_baseline) == (False, False, False)
    assert client.get(URL + finished).json()["requestId"] == row.id


@pytest.mark.parametrize(
    "binding,reason",
    [
        ({"status": "syncing"}, "repository_not_ready"),
        ({"status": "clone_failed"}, "repository_not_ready"),
        ({"clone_path": None}, "repository_not_ready"),
        ({"permissions": {"can_read": False}}, "repository_not_ready"),
        ({"remote_sha": None}, "repository_not_ready"),
        ({"status": "archived", "archived_at": datetime(2026, 1, 1, tzinfo=UTC)}, "repository_not_ready"),
        ({"remote_sha": "b" * 40}, "base_moved"),
    ],
)
def test_unready_or_moved_repository_creates_nothing(client, signed_in, project, engine, binding, reason):
    with engine.begin() as conn:
        conn.execute(update(t.repository_binding).values(**binding))
    assert start(client, signed_in, project).json()["reasons"] == [reason]
    assert count(engine, t.request) == count(engine, t.outbox) == 0
    with engine.connect() as conn:
        assert conn.scalar(select(t.bootstrap_link.c.request_id)) is None


def test_project_without_a_repository(client, signed_in, finished):  # noqa: F811
    project = link(client, signed_in, finished).json()["value"]["projectId"]
    assert start(client, signed_in, project).json()["reasons"] == ["repository_not_ready"]


def test_only_the_owner_of_a_bootstrapped_project(
    client,
    signed_in,
    project,
    member_project,
    make_project,
    bind_repository,
    app,
    owner,
    engine,
):
    plain = member_project("Plain")
    bind_repository(plain, remote_sha=SHA)
    assert start(client, signed_in, plain).json()["reasons"] == ["not_bootstrapped"]
    for identifier in (make_project("Hidden"), "missing"):
        assert start(client, signed_in, identifier).status_code == 404
    app.dependency_overrides[require_actor] = lambda: Actor(id=owner, kind="manager")
    assert start(client, signed_in, project).status_code in (403, 404)
    assert count(engine, t.request) == 0


def test_two_connections_start_one_request(client, signed_in, project, engine, app, settings):
    barrier = threading.Barrier(2, timeout=10)
    connections = set()

    def synchronize(conn, cursor, statement, parameters, context, executemany):
        if "FROM bootstrap_link" in statement and "FOR UPDATE" in statement:
            connections.add(id(conn.connection.driver_connection))
            barrier.wait()

    def submit(index):
        other = TestClient(app, base_url=settings.console_origin, cookies=client.cookies)
        return start(other, signed_in, project, f"race-{index}")

    event.listen(engine, "before_cursor_execute", synchronize)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = [
                item.result(timeout=30) for item in [pool.submit(submit, index) for index in range(2)]
            ]
    finally:
        event.remove(engine, "before_cursor_execute", synchronize)
    assert len(connections) == 2
    assert sorted(r.status_code for r in responses) == [201, 422]
    assert next(r for r in responses if r.status_code == 422).json()["reasons"] == ["already_started"]
    assert count(engine, t.request) == 1


def test_link_failure_rolls_back_the_request(client, signed_in, project, engine):
    def reject(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("UPDATE bootstrap_link"):
            raise RuntimeError("link_unavailable")

    event.listen(engine, "before_cursor_execute", reject)
    try:
        assert start(client, signed_in, project).status_code == 500
    finally:
        event.remove(engine, "before_cursor_execute", reject)
    assert count(engine, t.request) == count(engine, t.outbox) == count(engine, t.idempotency_record) == 0


@pytest.mark.parametrize("draft", [False, True])
def test_ordinary_route_refuses_the_workflow(client, signed_in, project, engine, draft):
    response = client.post(
        f"/api/v1/projects/{project}/requests",
        json={"title": "Scaffold", "workflow": "scaffold", "touchesUi": False, "draft": draft},
        headers=signed_in | {"Idempotency-Key": "ordinary"},
    )
    assert (response.status_code, response.json()["reasons"]) == (422, ["workflow_not_allowed"])
    assert count(engine, t.request) == 0


def test_cancelled_request_keeps_the_link(client, signed_in, project, engine):
    start(client, signed_in, project)
    with engine.begin() as conn:
        conn.execute(update(t.request).values(status="cancelled"))
    assert start(client, signed_in, project, "again").json()["reasons"] == ["already_started"]
    # Project vẫn nhận yêu cầu thường.
    response = client.post(
        f"/api/v1/projects/{project}/requests",
        json={"title": "First feature", "workflow": "small-change", "touchesUi": False},
        headers=signed_in | {"Idempotency-Key": "ordinary"},
    )
    assert response.status_code == 201


def test_scaffold_pins_active_edited_rules(client, signed_in, project, versioned, engine):
    from aegisflow.context import agent_versions as av
    from tests.context.test_agent_versions import row

    response = start(client, signed_in, project)
    assert response.status_code == 201
    _, edited = versioned
    with engine.connect() as conn:
        created = conn.execute(select(t.request)).one()
    assert created.agent_version == edited.version
    rules = av.load(row(edited)).registry.route_rules
    assert rules is not None
    assert created.route_rules == rules.model_dump(mode="json")


def test_start_with_design_uses_design_workflow(client, signed_in, project, engine):
    response = client.post(
        f"/api/v1/projects/{project}/bootstrap/scaffold",
        headers=signed_in | {"Idempotency-Key": "design"},
        json={"designChoice": "auto"},
    )
    assert response.status_code == 201
    with engine.connect() as conn:
        row = conn.execute(select(t.request)).one()
        assert row.workflow == "scaffold-design"
        assert row.design_choice == "auto"
