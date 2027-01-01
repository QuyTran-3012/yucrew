from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import func, select

from aegisflow.api.security import require_actor
from aegisflow.api.sessions import Actor
from aegisflow.db import tables as t


def test_create_project_replay_and_validation(client, signed_in, engine):
    headers = signed_in | {"Idempotency-Key": "new-project"}
    assert client.post("/api/v1/projects", json={"name": "  "}, headers=headers).status_code == 422
    first = client.post("/api/v1/projects", json={"name": " Shop "}, headers=headers)
    assert first.status_code == 201
    assert client.post("/api/v1/projects", json={"name": " Shop "}, headers=headers).json() == first.json()
    assert client.post("/api/v1/projects", json={"name": "Other"}, headers=headers).status_code == 409
    project_id = first.json()["value"]["projectId"]
    with engine.connect() as conn:
        assert conn.scalar(select(t.project.c.name).where(t.project.c.id == project_id)) == "Shop"
        assert (
            conn.scalar(
                select(func.count())
                .select_from(t.audit_log)
                .where(t.audit_log.c.project_id == project_id, t.audit_log.c.action == "project.create")
            )
            == 1
        )


def test_create_project_requires_csrf(client, signed_in):
    assert (
        client.post(
            "/api/v1/projects",
            json={"name": "Shop"},
            headers={"Idempotency-Key": "x", "Origin": signed_in["Origin"]},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/projects",
            json={"name": "Shop"},
            headers=signed_in | {"Idempotency-Key": "x", "Origin": "https://evil.example"},
        ).status_code
        == 403
    )


def test_create_project_concurrent_replay(client, signed_in, engine):
    headers = signed_in | {"Idempotency-Key": "project-race"}
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(
            pool.map(
                lambda _: client.post("/api/v1/projects", json={"name": "Race"}, headers=headers), range(2)
            )
        )
    assert [r.status_code for r in responses] == [201, 201]
    assert responses[0].json() == responses[1].json()
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.project).where(t.project.c.name == "Race")) == 1


def test_create_project_owner_only_and_name_rules(client, signed_in, app, owner):
    headers = signed_in | {"Idempotency-Key": "name-rules"}
    for name in ("", "\t\n", "bad\x00name"):
        assert client.post("/api/v1/projects", json={"name": name}, headers=headers).status_code == 422
    assert client.post("/api/v1/projects", json={"name": "x", "extra": 1}, headers=headers).status_code == 422
    assert client.post("/api/v1/projects", json={"name": "x"}, headers=signed_in).status_code == 422
    app.dependency_overrides[require_actor] = lambda: Actor(id=owner, kind="manager")
    try:
        assert client.post("/api/v1/projects", json={"name": "x"}, headers=headers).status_code == 404
    finally:
        app.dependency_overrides.pop(require_actor)
