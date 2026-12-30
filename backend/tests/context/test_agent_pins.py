import pytest
from sqlalchemy import select

from aegisflow.api.errors import ApiError
from aegisflow.context import agent_versions as av
from aegisflow.db import tables as t
from tests.api.conftest import *  # noqa: F403
from tests.context.test_agent_versions import product as product
from tests.context.test_agent_versions import row


def test_prepare_and_verify_detect_pointer_change(engine, db, product, owner):
    from aegisflow.context import agent_pins

    bundle = av.installed_bundle(*product)
    stage = next(iter(av.load(row(bundle)).config.prompts))
    edited = av.apply_changes(bundle, av.Changes(prompts={stage: "Prompt đã duyệt.\n"}))
    with engine.begin() as conn:
        av.save(conn, bundle, "installed", bundle.version)
        av.save(conn, edited, "edited", bundle.version)
    prepared = agent_pins.prepare(engine, bundle)
    assert prepared is not None and prepared.version == bundle.version
    with engine.begin() as conn:
        conn.execute(
            t.evaluation_version.insert().values(
                scope="global",
                revision=1,
                subject_version=edited.version,
                subject={},
                action="activate",
                profile="linux",
                reason="test",
                actor_id=owner,
                command_key="1",
            )
        )
    with engine.begin() as conn, pytest.raises(ApiError) as failure:
        agent_pins.verify(conn, bundle, prepared)
    assert failure.value.code == "agent_version_changed"
    active = agent_pins.prepare(engine, bundle)
    assert active is not None and active.version == edited.version
    root, settings = product
    prompt = next((root / "prompts/stages").glob("*.md"))
    prompt.write_text("Bản cài đã thay đổi.\n")
    newer = av.installed_bundle(root, settings)
    assert newer.version != bundle.version
    retained = agent_pins.prepare(engine, newer)
    assert retained is not None and retained.version == edited.version
    with engine.connect() as conn:
        assert conn.scalar(select(t.request.c.id)) is None


def test_simulated_prepare(engine, db):
    from aegisflow.context import agent_pins

    assert agent_pins.prepare(engine, None) is None


def test_api_start_twice_keeps_one_installed_snapshot(engine, db, product, monkeypatch):
    from fastapi.testclient import TestClient

    from aegisflow.api import app as module

    root, settings = product
    monkeypatch.setattr(module, "_REPOSITORY_ROOT", root)
    application = module.create_app(settings, engine)
    with TestClient(application):
        bundle = application.state.agent_bundle
        assert bundle is not None
    with engine.connect() as conn:
        before = conn.execute(select(t.agent_snapshot)).all()
    with TestClient(application):
        assert application.state.agent_bundle.version == bundle.version
    with engine.connect() as conn:
        after = conn.execute(select(t.agent_snapshot)).all()
    assert before == after and len(after) == 1
    assert after[0].origin == "installed" and after[0].base_version == bundle.version


def test_worker_start_twice_saves_installed_snapshot(engine, db, product, monkeypatch):
    from types import SimpleNamespace

    from aegisflow.orchestration import worker

    root, settings = product
    monkeypatch.setattr(
        worker, "Path", lambda *args: SimpleNamespace(resolve=lambda: SimpleNamespace(parents={3: root}))
    )
    monkeypatch.setattr(worker.Settings, "from_env", lambda env: settings)
    monkeypatch.setattr(worker, "make_engine", lambda url: engine)
    monkeypatch.setattr(worker.shutil, "which", lambda name: None)
    seen = []

    class Service:
        worker_id = "worker"

        def __init__(self, *args, **kwargs):
            seen.append(args[4].subject_version)

        def run(self, once):
            assert once

    monkeypatch.setattr(worker, "WorkerService", Service)
    monkeypatch.setattr("sys.argv", ["worker", "--once"])
    assert worker.main() == 0
    assert worker.main() == 0
    assert len(seen) == 2 and seen[0] == seen[1] and seen[0] is not None
    with engine.connect() as conn:
        snapshots = conn.execute(select(t.agent_snapshot)).all()
    assert len(snapshots) == 1 and snapshots[0].version == seen[0]


def test_api_without_context_saves_nothing(engine, db, settings, monkeypatch):
    from fastapi.testclient import TestClient

    from aegisflow.api import app as module

    monkeypatch.setattr(module, "load_context_config", lambda *args: None)
    application = module.create_app(settings, engine)
    with TestClient(application):
        assert application.state.agent_bundle is None
    with engine.connect() as conn:
        assert conn.scalar(select(t.agent_snapshot.c.version)) is None


def test_unloadable_snapshot_is_read_once_for_display(monkeypatch):
    from types import SimpleNamespace

    from aegisflow.context import agent_versions

    agent_versions.clear_cache()
    calls = []

    def broken(row):
        calls.append(row.version)
        raise agent_versions.AgentVersionError("snapshot_incompatible")

    monkeypatch.setattr(agent_versions, "load", broken)
    row = SimpleNamespace(version="v", content_digest="d")
    assert agent_versions.load_for_display(row) is None
    assert agent_versions.load_for_display(row) is None
    assert calls == ["v"]
    agent_versions.clear_cache()
    assert agent_versions.load_for_display(row) is None
    assert calls == ["v", "v"]
