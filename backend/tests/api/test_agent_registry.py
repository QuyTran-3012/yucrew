from pathlib import Path

from aegisflow.context import agent_versions


def test_registry_requires_session(client):
    assert client.get("/api/v1/agent-registry").status_code == 401


def test_registry_without_context(client, signed_in):
    response = client.get("/api/v1/agent-registry")
    assert response.status_code == 503
    assert response.json()["code"] == "context_config_unavailable"


def test_registry_installed(client, signed_in, app, engine, settings):
    root = Path(__file__).resolve().parents[3]
    bundle = agent_versions.installed_bundle(root, settings)
    with engine.begin() as conn:
        agent_versions.save(conn, bundle, "installed", bundle.version)
    app.state.agent_bundle = bundle
    response = client.get("/api/v1/agent-registry")
    assert response.status_code == 200
    body = response.json()
    assert body["version"] == body["installedVersion"] == bundle.version
    assert body["active"] is False and body["pointerRevision"] == 0
    assert len(body["stages"]) == len(app.state.registry.stages)
    assert {s["id"] for s in body["stages"]} == set(app.state.registry.stages)
    assert all(s["editable"] == (s["kind"] == "llm") for s in body["stages"])
    assert response.headers["etag"]


def test_edited_history_and_changed_base(client, signed_in, app, engine, settings, owner):
    from sqlalchemy import insert

    from aegisflow.db import tables as t

    original = agent_versions.installed_bundle(Path(__file__).resolve().parents[3], settings)
    loaded = agent_versions.materialize(original)
    first, second = tuple(loaded.config.prompts)[:2]
    edited = agent_versions.apply_changes(original, agent_versions.Changes(prompts={first: "Edited first."}))
    edited_again = agent_versions.apply_changes(
        edited, agent_versions.Changes(prompts={second: "Edited second."})
    )
    with engine.begin() as conn:
        for revision, bundle in enumerate((original, edited, edited_again), 1):
            agent_versions.save(conn, bundle, "installed" if revision == 1 else "edited", original.version)
            conn.execute(
                insert(t.evaluation_version).values(
                    scope="global",
                    revision=revision,
                    subject_version=bundle.version,
                    snapshot_version=bundle.version,
                    subject=bundle.subject.model_dump(mode="json"),
                    action="activate",
                    profile="test",
                    reason="test",
                    actor_id=owner,
                    command_key=f"key-{revision}",
                )
            )
    app.state.agent_bundle = original
    body = client.get("/api/v1/agent-registry").json()
    assert body["active"] and not body["baseChanged"] and body["pointerRevision"] == 3
    stages = {stage["id"]: stage for stage in body["stages"]}
    assert stages[first]["settings"]["prompt"] == "Edited first."
    assert stages[second]["settings"]["prompt"] == "Edited second."
    assert stages[first]["versionNumber"] == stages[second]["versionNumber"] == 2
    app.state.agent_bundle = edited
    body = client.get("/api/v1/agent-registry").json()
    assert body["baseChanged"] and body["version"] == edited_again.version
    assert next(s for s in body["stages"] if s["id"] == first)["settings"]["prompt"] == "Edited first."
    corrupt = agent_versions.apply_changes(
        edited_again, agent_versions.Changes(prompts={first: "Corrupt version."})
    )
    with engine.begin() as conn:
        conn.execute(
            insert(t.agent_snapshot).values(
                version=corrupt.version,
                base_version=original.version,
                content_digest="0" * 64,
                content=corrupt.model_dump(mode="json"),
                subject=corrupt.subject.model_dump(mode="json"),
                origin="edited",
            )
        )
        conn.execute(
            insert(t.evaluation_version).values(
                scope="global",
                revision=4,
                subject_version=corrupt.version,
                snapshot_version=corrupt.version,
                subject=corrupt.subject.model_dump(mode="json"),
                action="activate",
                profile="test",
                reason="test",
                actor_id=owner,
                command_key="key-4",
            )
        )
    response = client.get("/api/v1/agent-registry")
    assert response.status_code == 503
    assert response.json()["code"] == "snapshot_corrupt"


def test_first_approval_is_version_two_only_for_the_changed_stage(
    client, signed_in, app, engine, settings, owner
):
    from sqlalchemy import insert

    from aegisflow.db import tables as t

    original = agent_versions.installed_bundle(Path(__file__).resolve().parents[3], settings)
    first, second = tuple(agent_versions.materialize(original).config.prompts)[:2]
    edited = agent_versions.apply_changes(original, agent_versions.Changes(prompts={first: "Edited first."}))
    with engine.begin() as conn:
        agent_versions.save(conn, original, "installed", original.version)
        agent_versions.save(conn, edited, "edited", original.version)
        conn.execute(
            insert(t.evaluation_version).values(
                scope="global",
                revision=1,
                subject_version=edited.version,
                snapshot_version=edited.version,
                subject=edited.subject.model_dump(mode="json"),
                action="activate",
                profile="test",
                reason="test",
                actor_id=owner,
                command_key="first-approval",
            )
        )
    app.state.agent_bundle = original
    stages = {s["id"]: s for s in client.get("/api/v1/agent-registry").json()["stages"]}
    assert (stages[first]["versionNumber"], stages[second]["versionNumber"]) == (2, 1)


def test_digest_only_history_counts_each_unknown_activation(client, signed_in, app, engine, settings, owner):
    from sqlalchemy import insert

    from aegisflow.db import tables as t

    bundle = agent_versions.installed_bundle(Path(__file__).resolve().parents[3], settings)
    with engine.begin() as conn:
        agent_versions.save(conn, bundle, "installed", bundle.version)
        for revision in range(1, 4):
            conn.execute(
                insert(t.evaluation_version).values(
                    scope="global",
                    revision=revision,
                    subject_version=bundle.version,
                    snapshot_version=bundle.version if revision == 3 else None,
                    subject=bundle.subject.model_dump(mode="json"),
                    action="activate",
                    profile="test",
                    reason="test",
                    actor_id=owner,
                    command_key=f"history-{revision}",
                )
            )
    app.state.agent_bundle = bundle
    response = client.get("/api/v1/agent-registry")
    assert response.status_code == 200
    for stage in response.json()["stages"]:
        if stage["editable"]:
            assert stage["contentMissing"] is True
            assert stage["versionNumber"] == 3


def test_manager_reads_the_registry_without_paths_or_secrets(client, signed_in, app, engine, settings, owner):
    import json
    import re

    from aegisflow.api.security import require_actor
    from aegisflow.api.sessions import Actor

    root = Path(__file__).resolve().parents[3]
    bundle = agent_versions.installed_bundle(root, settings)
    with engine.begin() as conn:
        agent_versions.save(conn, bundle, "installed", bundle.version)
    app.state.agent_bundle = bundle
    app.dependency_overrides[require_actor] = lambda: Actor(id=owner, kind="manager")
    try:
        response = client.get("/api/v1/agent-registry")
    finally:
        app.dependency_overrides.pop(require_actor, None)
    assert response.status_code == 200
    for stage in response.json()["stages"]:
        assert stage["readOnly"]["sandbox"] == (stage["kind"] == "llm")
    text = json.dumps(response.json())
    assert str(root) not in text and str(Path.home()) not in text
    assert settings.database_url not in text
    assert not re.search(r"sk-[A-Za-z0-9]|gh[pousr]_[A-Za-z0-9]|BEGIN [A-Z ]*PRIVATE KEY", text)
