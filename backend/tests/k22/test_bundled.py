"""Bản cài mới dùng ngay Library đi kèm, không qua Agent Registry."""

import json
from pathlib import Path

import pytest
from sqlalchemy import func, select

from aegisflow.context import agent_versions
from aegisflow.contracts.library import LibraryScope
from aegisflow.db import tables as t
from aegisflow.evaluation.subject import load_installed
from aegisflow.library import bindings, bundled, lifecycle, loader, scan
from aegisflow.library.loader import LibraryError
from tests.api.conftest import *  # noqa: F403
from tests.k22.library_support import small_library

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def on(settings):
    return settings.model_copy(update={"library": "bundled"})


def _rows(conn):
    tables = (t.library_release, t.library_item, t.audit_log, t.actor)
    return tuple(conn.scalar(select(func.count()).select_from(table)) for table in tables)


def test_every_reader_of_the_installed_version_agrees(settings, on):
    off = agent_versions.installed_bundle(ROOT, settings)
    bundle = agent_versions.installed_bundle(ROOT, on)
    assert off.library_policy is None and not any(f.path.startswith("library/") for f in off.files)
    assert load_installed(settings).version == off.version
    assert bundle.version != off.version
    assert load_installed(on).version == bundle.version
    assert bundle.library_policy is not None
    assert bundle.library_policy.library_digest == loader.read_library(ROOT / "library").digest


def test_the_api_installs_the_same_version(engine, on):
    from fastapi.testclient import TestClient

    from aegisflow.api.app import create_app

    app = create_app(on, engine)
    with TestClient(app):
        assert app.state.subject.version == app.state.agent_bundle.version
        assert app.state.agent_bundle.version == agent_versions.installed_bundle(ROOT, on).version


def test_the_shipped_library_is_approved_before_an_owner_exists_and_only_once(engine):
    with engine.begin() as conn:
        first = bundled.ensure(conn, ROOT)
        before = _rows(conn)
    assert first.state == "approved"
    with engine.begin() as conn:
        assert conn.scalar(select(t.actor.c.kind).where(t.actor.c.id == bundled.ACTOR)) == "worker"
        assert bundled.ensure(conn, ROOT) == first
        assert _rows(conn) == before


def test_an_update_adds_a_release_and_keeps_the_old_one(engine, tmp_path):
    small_library(tmp_path / "one/library", (("a" * 64, None),))
    small_library(tmp_path / "two/library", (("b" * 64, None),))
    with engine.begin() as conn:
        first = bundled.ensure(conn, tmp_path / "one")
        second = bundled.ensure(conn, tmp_path / "two")
        assert int(second.version[1:]) == int(first.version[1:]) + 1
        assert lifecycle.released(conn, first.digest).digest == first.digest


def test_a_withdrawn_source_does_not_stop_the_start_and_stays_withdrawn(engine, tmp_path, owner):
    from aegisflow.library.withdrawal import inherit

    small_library(tmp_path / "library", (("a" * 64, None),))
    with engine.begin() as conn:
        conn.execute(
            t.library_revocation.insert().values(
                source_digest="a" * 64, reason="rights", revision=1, actor_id=owner
            )
        )
        inherit(conn, (), owner)
        release = bundled.ensure(conn, tmp_path)
        assert release.state == "approved"
        assert lifecycle.released(conn, release.digest).rights
        # Người bấm duyệt trên trang vẫn bị chặn như cũ.
        with pytest.raises(LibraryError, match="library_revoked"):
            lifecycle.approve(conn, release.digest, release.revision, owner)


def test_a_broken_proof_stops_the_installation(engine, tmp_path):
    root = small_library(tmp_path / "library", (("a" * 64, None),))
    path = root / "stacks/typescript/checks.json"
    checks = json.loads(path.read_text())
    checks[0]["receipt"] = "0" * 64
    path.write_text(json.dumps(checks))
    with engine.connect() as conn, pytest.raises(LibraryError, match="receipt_invalid"):
        bundled.ensure(conn, tmp_path)


def test_agents_use_it_with_no_version_switched_on(client, signed_in, engine, app, on, owner, member_project):
    bundle = agent_versions.installed_bundle(ROOT, on)
    with engine.begin() as conn:
        release = bundled.ensure(conn, ROOT)
        agent_versions.save(conn, bundle, "installed", bundle.version)
    app.state.agent_bundle = bundle
    assert client.get("/api/v1/library/releases").json()["items"][0]["active"] is True
    with engine.connect() as conn:
        found = scan.effective(conn, bundle.version)
    assert found is not None and found[0] == release.digest
    project = member_project("fresh")
    scope = LibraryScope(path="src", stack_id="typescript", versions={"typescript": "5.9.3"})
    loaded = agent_versions.materialize(bundle)
    with engine.begin() as conn:
        assert bindings.pin(conn, project, loaded) is None
        bindings.confirm(conn, project, (scope,), stacks=found[1], expected_revision=0, actor_id=owner)
        pinned = bindings.pin(conn, project, loaded)
    assert pinned is not None and pinned["scopes"][0]["stack_id"] == "typescript"
