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
    assert body["agentVersionState"] == "ok"
    assert client.get("/api/v1/portfolio").json()["agentVersionState"] == "ok"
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
    assert response.status_code == 200
    assert response.json()["agentVersionState"] == "snapshot_corrupt"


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


def test_foreign_compiler_state_in_registry_and_portfolio(
    client, signed_in, app, engine, settings, owner, monkeypatch, caplog, member_project
):
    from sqlalchemy import insert

    from aegisflow.db import tables as t

    installed = agent_versions.installed_bundle(Path(__file__).resolve().parents[3], settings)
    foreign = installed.model_copy(
        update={"subject": installed.subject.model_copy(update={"compiler": "f" * 64})}
    )
    with engine.begin() as conn:
        agent_versions.save(conn, foreign, "edited", installed.version, validated=True)
        conn.execute(
            insert(t.evaluation_version).values(
                scope="global",
                revision=1,
                subject_version=foreign.version,
                snapshot_version=foreign.version,
                subject=foreign.subject.model_dump(mode="json"),
                action="activate",
                profile="test",
                reason="test",
                actor_id=owner,
                command_key="foreign-compiler",
            )
        )
    from aegisflow.context.agent_statistics import StatisticsVersionError, refresh

    try:
        refresh(engine, installed.version)
    except StatisticsVersionError as error:
        assert error.code == "snapshot_incompatible"
        assert error.version == foreign.version
    else:
        raise AssertionError("foreign compiler was accepted")

    from unittest.mock import MagicMock

    from aegisflow.ask_manager import schedule
    from aegisflow.orchestration import worker
    from aegisflow.orchestration.policy import EnginePolicy

    service = worker.WorkerService(
        engine, MagicMock(), MagicMock(), MagicMock(), EnginePolicy(subject_version=installed.version), ""
    )
    for name in ("_beat", "_repositories", "_relay", "_fairness"):
        monkeypatch.setattr(service, name, lambda: None)
    monkeypatch.setattr(schedule, "run_due", lambda *args: None)
    for name in (
        "_next_reconciliation_release",
        "_next_redelivery",
        "_next_library",
        "_next_scan",
        "_next_probe",
        "_next_runtime_retry",
    ):
        setattr(service, name, float("inf"))
    for _ in range(2):
        service._next_statistics = 0
        service.tick()
    lines = [line for line in caplog.text.splitlines() if "maintenance statistics" in line]
    assert len(lines) == 1
    assert "snapshot_incompatible" in lines[0] and foreign.version[:10] in lines[0]

    agent_versions.clear_cache()
    original_load = agent_versions.load
    calls = []

    def counted_load(*args, **kwargs):
        calls.append(1)
        return original_load(*args, **kwargs)

    monkeypatch.setattr(agent_versions, "load", counted_load)
    from sqlalchemy import event

    statements = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        with engine.connect() as conn:
            assert agent_versions.version_state(conn, installed) == "snapshot_incompatible"
            statements.clear()
            assert agent_versions.version_state(conn, installed) == "snapshot_incompatible"
        assert all("agent_snapshot.content," not in statement for statement in statements)
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert len(calls) == 1
    app.state.agent_bundle = installed
    project = member_project("agent-error")
    from sqlalchemy import func, select

    with engine.connect() as conn:
        before = tuple(
            conn.scalar(select(func.count()).select_from(table)) for table in (t.request, t.event, t.outbox)
        )
    response = client.post(
        f"/api/v1/projects/{project}/requests",
        json={"title": "Example", "workflow": "feature", "touchesUi": False},
        headers=signed_in | {"Idempotency-Key": "foreign-request"},
    )
    assert (response.status_code, response.json()["code"]) == (409, "snapshot_incompatible")
    with engine.connect() as conn:
        assert (
            tuple(
                conn.scalar(select(func.count()).select_from(table))
                for table in (t.request, t.event, t.outbox)
            )
            == before
        )
    for url in ("/api/v1/portfolio", "/api/v1/agent-registry"):
        response = client.get(url)
        assert response.status_code == 200
        assert response.json()["agentVersionState"] == "snapshot_incompatible"


def test_fresh_install_without_snapshot_is_ok(client, signed_in, app, settings):
    installed = agent_versions.installed_bundle(Path(__file__).resolve().parents[3], settings)
    stage = next(iter(agent_versions.materialize(installed).config.prompts))
    app.state.agent_bundle = agent_versions.apply_changes(
        installed, agent_versions.Changes(prompts={stage: "A unique valid prompt for the missing snapshot."})
    )
    assert client.get("/api/v1/portfolio").json()["agentVersionState"] == "ok"
    assert client.get("/api/v1/agent-registry").json()["agentVersionState"] == "ok"
