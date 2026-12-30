from pathlib import Path

import pytest
from sqlalchemy import func, select, update

from aegisflow.api.previews import request_preview
from aegisflow.db import tables as t
from aegisflow.design.errors import DesignRejected
from aegisflow.design.preview_server import PreviewServer
from tests.api.conftest import *  # noqa: F401,F403
from tests.api.test_previews import preview_gate as _preview_gate

preview_gate = _preview_gate


class FakeAppRelay:
    def __init__(self, sha):
        self.commit_sha = sha
        self.socket_path = Path("/unused.sock")
        self.closed = False

    def close(self):
        self.closed = True


def state(engine):
    with engine.connect() as conn:
        return conn.execute(select(t.preview)).one()


def open_one(engine, gate):
    with engine.begin() as conn:
        return request_preview(conn, gate.project_id, gate.request_id, install_id="test-previews")


def test_whole_life_and_decision_revokes_within_two_loops(engine, preview_gate, monkeypatch):
    built = []

    def build(row):
        # Không còn khóa hàng trong lúc chạy adapter.
        with engine.begin() as conn:
            conn.execute(select(t.preview).where(t.preview.c.id == row.id).with_for_update(nowait=True))
        result = FakeAppRelay(row.commit_sha)
        built.append(result)
        return result

    server = PreviewServer(engine, "test-previews", build=build, cleanup=lambda: None)
    register = server.previews.register
    registered_statuses = []

    def register_before_ready(*args):
        registered_statuses.append(state(engine).status)
        return register(*args)

    monkeypatch.setattr(server.previews, "register", register_before_ready)
    server.start()
    grant = open_one(engine, preview_gate)
    assert grant.token is not None
    server.tick()
    assert state(engine).status == "ready"
    assert registered_statuses == ["building"]
    host = f"pv-{grant.id}.localhost"
    assert server.previews.check(host, grant.token, opening=True)[0] == 200
    assert server.previews.check(host, grant.token, opening=True)[0] == 403
    with engine.begin() as conn:
        conn.execute(update(t.gate).values(closed_at=func.now(), closed_reason="superseded"))
    assert server.previews.check(host, grant.token, opening=True)[0] == 403
    server.tick()
    server.tick()
    assert built[0].closed
    assert state(engine).status == "closed"
    assert not server.previews.live(host)
    server.stop()


def test_restart_closes_open_rows_and_cleans_only_own_install(engine, preview_gate):
    grant = open_one(engine, preview_gate)
    cleaned = []
    server = PreviewServer(
        engine, "test-previews", build=lambda _: None, cleanup=lambda: cleaned.append("own-install")
    )
    server.start()
    assert cleaned == ["own-install"]
    assert state(engine).reason == "server_restarted"
    assert state(engine).closed_at is not None
    assert not server.previews.live(f"pv-{grant.id}.localhost")
    server.stop()


@pytest.mark.parametrize("failure", ["build_failed", "source_changed"])
def test_build_failure_or_changed_source_never_registers(engine, preview_gate, failure):
    resources = []

    def build(row):
        if failure == "build_failed":
            raise DesignRejected("app_build_failed")
        result = FakeAppRelay("c" * 40)
        resources.append(result)
        return result

    server = PreviewServer(engine, "test-previews", build=build, cleanup=lambda: None)
    server.start()
    grant = open_one(engine, preview_gate)
    server.tick()
    row = state(engine)
    assert row.status == "failed"
    assert row.reason == ("app_build_failed" if failure == "build_failed" else failure)
    assert all(resource.closed for resource in resources)
    assert not server.previews.live(f"pv-{grant.id}.localhost")
    server.stop()


def test_close_during_build_cannot_publish(engine, preview_gate):
    result = FakeAppRelay("b" * 40)

    def build(row):
        with engine.begin() as conn:
            conn.execute(
                update(t.preview)
                .where(t.preview.c.id == row.id)
                .values(status="closed", reason="owner_closed", closed_at=func.now())
            )
        return result

    server = PreviewServer(engine, "test-previews", build=build, cleanup=lambda: None)
    server.start()
    grant = open_one(engine, preview_gate)
    server.tick()
    assert result.closed
    assert state(engine).status == "closed"
    assert not server.previews.live(f"pv-{grant.id}.localhost")
    server.stop()


def test_stop_closes_and_revokes(engine, preview_gate):
    result = FakeAppRelay("b" * 40)
    server = PreviewServer(engine, "test-previews", build=lambda _: result, cleanup=lambda: None)
    server.start()
    grant = open_one(engine, preview_gate)
    server.tick()
    server.stop()
    assert result.closed
    assert state(engine).reason == "server_stopped"
    assert not server.previews.live(f"pv-{grant.id}.localhost")


def test_second_server_cannot_close_first_servers_preview(engine, preview_gate):
    first = PreviewServer(
        engine, "test-previews", build=lambda row: FakeAppRelay(row.commit_sha), cleanup=lambda: None
    )
    second = PreviewServer(engine, "test-previews", build=lambda _: None, cleanup=lambda: None)
    try:
        first.start()
        open_one(engine, preview_gate)
        first.tick()
        with pytest.raises(DesignRejected, match="preview_server_running"):
            second.start()
        second.stop()
        assert state(engine).status == "ready"
    finally:
        first.stop()


def test_rebuilt_commit_is_checked_before_any_app_is_started(engine, preview_gate, settings, monkeypatch):
    from aegisflow.api.blobs import BlobStore
    from aegisflow.design import origins, preview_server

    gate = preview_gate
    builder = preview_server.Builder(
        engine, settings.model_copy(update={"preview_install_id": "test-previews"})
    )
    data = b"diff fixture"
    digest = BlobStore(settings.data_dir).write(data)
    with engine.begin() as conn:
        prototype = conn.execute(select(t.artifact).where(t.artifact.c.kind == "prototype")).one()
        values = dict(prototype._mapping) | {
            "id": "preview-patch",
            "kind": "patch",
            "content": None,
            "sha256": digest,
            "blob_sha256": digest,
            "size_bytes": len(data),
        }
        conn.execute(t.artifact.insert().values(values))
        conn.execute(
            update(t.artifact)
            .where(t.artifact.c.id == prototype.id)
            .values(content={"mode": "static_html", "patch_sha256": digest})
        )
    open_one(engine, gate)
    row = state(engine)
    called = []

    def rebuild(clone, base, patch, **kwargs):
        called.append((base, patch == data, kwargs["request_id"]))
        return "c" * 40, "d" * 40

    monkeypatch.setattr(origins, "prototype_commit", rebuild)
    monkeypatch.setattr(origins, "load_ui", lambda *a: object())
    with pytest.raises(DesignRejected, match="source_changed"):
        builder._source(row)
    assert called == [("a" * 40, True, gate.request_id)]


def test_expired_preview_stops_without_waiting_for_next_request(engine, preview_gate):
    from datetime import timedelta

    resource = FakeAppRelay("b" * 40)
    server = PreviewServer(engine, "test-previews", build=lambda _: resource, cleanup=lambda: None)
    server.start()
    open_one(engine, preview_gate)
    server.tick()
    with engine.connect() as conn:
        row = conn.execute(select(t.preview)).one()
    from aegisflow.design import preview_server

    original = preview_server.still_allowed

    def expired(conn, item):
        return original(conn, item, now=row.expires_at + timedelta(seconds=1))

    from unittest.mock import patch

    with patch.object(preview_server, "still_allowed", expired):
        server.tick()
        server.tick()
    assert resource.closed
    assert state(engine).status == "closed"
    server.stop()


def test_preview_port_configuration():
    from aegisflow.design.preview_server import preview_port

    assert preview_port({}) == 8102
    assert preview_port({"YUCREW_PREVIEW_PORT": "12037"}) == 12037
    for value in ("0", "65536", "invalid", ""):
        with pytest.raises(ValueError, match="preview_port_invalid"):
            preview_port({"YUCREW_PREVIEW_PORT": value})
