from pathlib import Path

import pytest
from sqlalchemy import func, select

from aegisflow.context import agent_versions
from aegisflow.db import tables as t


@pytest.fixture
def registry(app, engine, settings):
    bundle = agent_versions.installed_bundle(Path(__file__).resolve().parents[3], settings)
    with engine.begin() as conn:
        agent_versions.save(conn, bundle, "installed", bundle.version)
    app.state.agent_bundle = bundle
    return next(iter(agent_versions.materialize(bundle).config.prompts))


def test_draft_edit_stale_and_discard(client, signed_in, registry):
    headers = signed_in | {"Idempotency-Key": "create"}
    body = {"stageId": registry, "changes": {"prompts": {registry: "First draft."}}}
    created = client.post("/api/v1/agent-drafts", json=body, headers=headers)
    assert created.status_code == 200
    assert client.post("/api/v1/agent-drafts", json=body, headers=headers).json() == created.json()
    draft_id = created.json()["value"]["id"]
    url = f"/api/v1/agent-drafts/{draft_id}"
    initial = client.get(url)
    assert initial.status_code == 200
    edit = {"changes": {"prompts": {registry: "Updated draft."}}, "revision": initial.json()["revision"]}
    edit_headers = signed_in | {"Idempotency-Key": "edit", "If-Match": initial.headers["etag"]}
    assert client.post(url, json=edit, headers=edit_headers).status_code == 200
    assert client.post(url, json=edit, headers=edit_headers | {"Idempotency-Key": "stale"}).status_code == 412
    current = client.get(url)
    assert current.json()["changes"]["prompts"][registry] == "Updated draft."
    assert (
        client.post(
            url + "/discard",
            json={"revision": current.json()["revision"]},
            headers=signed_in | {"Idempotency-Key": "discard", "If-Match": current.headers["etag"]},
        ).status_code
        == 200
    )


@pytest.mark.parametrize("field", ["write_mode", "tools", "network"])
def test_forbidden_fields_do_not_write(client, signed_in, registry, engine, field):
    response = client.post(
        "/api/v1/agent-drafts",
        json={"stageId": registry, "changes": {field: {}}},
        headers=signed_in | {"Idempotency-Key": "invalid"},
    )
    assert response.status_code == 422
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.agent_draft)) == 0


def test_source_revocation_hides_all_commands(client, signed_in, registry, engine, member_project, owner):
    from sqlalchemy import delete, insert

    project = member_project("draft-source")
    headers = signed_in | {"Idempotency-Key": "source-create"}
    created = client.post(
        "/api/v1/agent-drafts",
        json={"stageId": registry, "changes": {"prompts": {registry: "Private text."}}},
        headers=headers,
    )
    draft_id = created.json()["value"]["id"]
    url = f"/api/v1/agent-drafts/{draft_id}"
    initial = client.get(url)
    with engine.begin() as conn:
        conn.execute(
            insert(t.agent_draft_source).values(
                draft_id=draft_id,
                project_id=project,
                kind="learn",
                source_id="source",
                source_digest="a" * 64,
            )
        )
        conn.execute(
            delete(t.project_member).where(
                t.project_member.c.project_id == project, t.project_member.c.actor_id == owner
            )
        )
    assert client.get(url).status_code == 404
    assert all(item["id"] != draft_id for item in client.get("/api/v1/agent-drafts").json()["items"])
    for index, (suffix, body) in enumerate(
        (("", {"changes": {}, "revision": 1}), ("/discard", {"revision": 1}), ("/rebase", {"revision": 1}))
    ):
        response = client.post(
            url + suffix,
            json=body,
            headers=signed_in | {"Idempotency-Key": f"source-{index}", "If-Match": initial.headers["etag"]},
        )
        assert response.status_code == 404
    assert (
        client.post(
            "/api/v1/agent-drafts",
            json={"stageId": registry, "changes": {"prompts": {registry: "Private text."}}},
            headers=headers,
        ).status_code
        == 404
    )

    assert (
        client.post(
            "/api/v1/agent-drafts", json={"stageId": registry, "changes": {}}, headers=headers
        ).status_code
        == 404
    )


def test_duplicate_and_audit_redaction(client, signed_in, registry, engine):
    import json

    prompt = "Unpublished draft text."
    body = {"stageId": registry, "changes": {"prompts": {registry: prompt}}}
    first = client.post("/api/v1/agent-drafts", json=body, headers=signed_in | {"Idempotency-Key": "one"})
    assert first.status_code == 200
    second = client.post("/api/v1/agent-drafts", json=body, headers=signed_in | {"Idempotency-Key": "two"})
    assert second.status_code == 409 and second.json()["code"] == "draft_exists"
    with engine.connect() as conn:
        audit = conn.execute(select(t.audit_log.c.detail)).scalars().all()
        records = conn.execute(select(t.idempotency_record.c.response)).scalars().all()
        events = conn.execute(select(t.event.c.payload)).scalars().all()
    assert prompt not in json.dumps([audit, records, events])


def test_two_creations_race(client, signed_in, registry):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    barrier = Barrier(2, timeout=10)
    body = {"stageId": registry, "changes": {"prompts": {registry: "Concurrent draft."}}}

    def create(index):
        barrier.wait()
        return client.post(
            "/api/v1/agent-drafts", json=body, headers=signed_in | {"Idempotency-Key": f"race-{index}"}
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(create, range(2)))
    assert sorted(response.status_code for response in responses) == [200, 409]


def test_manager_cannot_read_or_write(client, signed_in, registry, app, owner):
    from aegisflow.api.security import require_actor
    from aegisflow.api.sessions import Actor

    app.dependency_overrides[require_actor] = lambda: Actor(id=owner, kind="manager")
    try:
        assert client.get("/api/v1/agent-drafts").status_code == 404
        response = client.post(
            "/api/v1/agent-drafts",
            json={"stageId": registry, "changes": {}},
            headers=signed_in | {"Idempotency-Key": "manager"},
        )
        assert response.status_code == 404
    finally:
        app.dependency_overrides.pop(require_actor, None)


def test_rebase_after_pointer_change(client, signed_in, registry, app, engine, owner):
    from sqlalchemy import insert

    base = app.state.agent_bundle
    body = {"stageId": registry, "changes": {"prompts": {registry: "Draft for rebase.\n"}}}
    created = client.post(
        "/api/v1/agent-drafts", json=body, headers=signed_in | {"Idempotency-Key": "rebase-create"}
    )
    url = "/api/v1/agent-drafts/" + created.json()["value"]["id"]
    before = client.get(url)
    assert "Draft for rebase." in before.json()["diff"]["prompts"][registry]["unified"]
    new_bundle = agent_versions.apply_changes(base, agent_versions.Changes(prompts={registry: "New base.\n"}))
    with engine.begin() as conn:
        agent_versions.save(conn, new_bundle, "edited", base.version)
        conn.execute(
            insert(t.evaluation_version).values(
                scope="global",
                revision=1,
                subject_version=new_bundle.version,
                snapshot_version=new_bundle.version,
                subject=new_bundle.subject.model_dump(mode="json"),
                action="activate",
                profile="test",
                reason="test",
                actor_id=owner,
                command_key="pointer",
            )
        )
    assert client.get(url).json()["baseEffective"] is False
    result = client.post(
        url + "/rebase",
        json={"revision": before.json()["revision"]},
        headers=signed_in | {"Idempotency-Key": "rebase", "If-Match": before.headers["etag"]},
    )
    assert result.status_code == 200
    after = client.get(url).json()
    assert after["baseEffective"] is True and after["base"] == new_bundle.version
    assert after["diff"]["prompts"][registry]["old"] == "New base.\n"


def test_reject_changes_for_another_stage(client, signed_in, registry, app):
    other = next(
        key for key, stage in app.state.registry.stages.items() if stage.kind == "llm" and key != registry
    )
    response = client.post(
        "/api/v1/agent-drafts",
        json={"stageId": registry, "changes": {"prompts": {other: "Other stage."}}},
        headers=signed_in | {"Idempotency-Key": "wrong-stage"},
    )
    assert response.status_code == 422


def test_list_has_keyset_pages(client, signed_in, registry, app):
    other = next(
        key for key, stage in app.state.registry.stages.items() if stage.kind == "llm" and key != registry
    )
    for i, stage in enumerate((registry, other)):
        result = client.post(
            "/api/v1/agent-drafts",
            json={"stageId": stage, "changes": {}},
            headers=signed_in | {"Idempotency-Key": f"page-{i}"},
        )
        assert result.status_code == 200
    first = client.get("/api/v1/agent-drafts", params={"limit": 1}).json()
    second = client.get("/api/v1/agent-drafts", params={"limit": 1, "cursor": first["nextCursor"]}).json()
    assert len(first["items"]) == len(second["items"]) == 1
    assert first["items"][0]["id"] != second["items"][0]["id"]
    assert second["nextCursor"] is None


def test_role_change_conflicts_with_other_stage(client, signed_in, app, registry):
    stages = app.state.registry.stages
    pair = next(
        (a, b, first.role)
        for a, first in stages.items()
        for b, second in stages.items()
        if a != b and first.kind == second.kind == "llm" and first.role == second.role
    )
    first, second, role = pair
    a = client.post(
        "/api/v1/agent-drafts",
        json={"stageId": first, "changes": {"model_tier": {role: "strong"}}},
        headers=signed_in | {"Idempotency-Key": "role-a"},
    )
    b = client.post(
        "/api/v1/agent-drafts",
        json={"stageId": second, "changes": {}},
        headers=signed_in | {"Idempotency-Key": "role-b"},
    )
    assert a.status_code == 200
    assert b.status_code == 409 and b.json()["code"] == "draft_exists"


def test_edit_clears_check(client, signed_in, registry, engine):
    from sqlalchemy import update

    created = client.post(
        "/api/v1/agent-drafts",
        json={"stageId": registry, "changes": {}},
        headers=signed_in | {"Idempotency-Key": "check-create"},
    )
    draft_id = created.json()["value"]["id"]
    with engine.begin() as conn:
        conn.execute(
            update(t.agent_draft)
            .where(t.agent_draft.c.id == draft_id)
            .values(state="checked", checked_digest="b" * 64, check_result={"passed": True})
        )
    url = f"/api/v1/agent-drafts/{draft_id}"
    before = client.get(url)
    edited = client.post(
        url,
        json={"revision": 1, "changes": {}},
        headers=signed_in | {"Idempotency-Key": "check-edit", "If-Match": before.headers["etag"]},
    )
    assert edited.status_code == 200
    after = client.get(url).json()
    assert after["state"] == "open" and after["checkedDigest"] is None and after["checkResult"] is None


def test_credentials_not_stored_in_draft(client, signed_in, registry, engine):
    value = "sk" + "-" + "z" * 30
    response = client.post(
        "/api/v1/agent-drafts",
        json={"stageId": registry, "changes": {"prompts": {registry: value}}},
        headers=signed_in | {"Idempotency-Key": "secret-rejected"},
    )
    assert response.status_code == 422 and response.json()["code"] == "prompt_secret"
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.agent_draft)) == 0


def test_unreadable_base_keeps_the_draft_visible(client, signed_in, registry, monkeypatch):
    from aegisflow.api import agent_drafts
    from aegisflow.context.agent_bundle import AgentVersionError

    created = client.post(
        "/api/v1/agent-drafts",
        json={"stageId": registry, "changes": {"prompts": {registry: "Kept text."}}},
        headers=signed_in | {"Idempotency-Key": "corrupt"},
    )

    def broken(_row):
        raise AgentVersionError("snapshot_corrupt")

    monkeypatch.setattr(agent_drafts, "load", broken)
    listed = client.get("/api/v1/agent-drafts")
    assert listed.status_code == 200
    item = listed.json()["items"][0]
    assert item["id"] == created.json()["value"]["id"] and item["diff"] is None
    assert item["changes"]["prompts"][registry] == "Kept text."
