"""Tiến trình preview riêng; gateway và vòng thu hồi dùng chung lease trong database."""

import logging
import os
import signal
import tempfile
import threading
import time
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import uvicorn
from sqlalchemy import Engine, func, select, text, update

from aegisflow.db import tables as t
from aegisflow.db.engine import make_engine
from aegisflow.design.app_server import AppServer, node_image
from aegisflow.design.errors import DesignRejected
from aegisflow.design.origins import OPEN, rebuild_source, still_allowed
from aegisflow.design.shared_run import remove_snapshot, snapshot_commit
from aegisflow.execution.stage_runtime import dependencies_installer
from aegisflow.runtime.docker import Docker
from aegisflow.runtime.network import NetworkPool
from aegisflow.runtime.preview import Previews, PreviewScope, preview_app
from aegisflow.runtime.preview_relay import PreviewRelay
from aegisflow.runtime.sandbox import Grant, Limits
from aegisflow.runtime.worker_temp import temporary_path
from aegisflow.settings import Settings

log = logging.getLogger(__name__)


class PreviewServer:
    def __init__(self, engine: Engine, install_id: str, *, build, cleanup):
        self.engine, self.install_id = engine, install_id
        self.build, self.cleanup = build, cleanup
        self.active: dict[str, Any] = {}
        self.previews = Previews(still_allowed=self.allowed, clock=lambda: datetime.now(UTC))
        self.guard = None

    def allowed(self, scope: PreviewScope) -> bool:
        with self.engine.connect() as conn:
            row = conn.execute(
                select(t.preview).where(
                    t.preview.c.id == scope.attempt_id,
                    t.preview.c.install_id == self.install_id,
                    t.preview.c.project_id == scope.project_id,
                    t.preview.c.request_id == scope.request_id,
                )
            ).first()
            return row is not None and row.status == "ready" and still_allowed(conn, row)

    def start(self):
        self.guard = self.engine.connect()
        key = "preview-server:" + self.install_id
        if not self.guard.scalar(
            text("SELECT pg_try_advisory_lock(hashtextextended(:key, 0))"), {"key": key}
        ):
            self.guard.close()
            self.guard = None
            raise DesignRejected("preview_server_running")
        self.guard.commit()
        try:
            self._close_open("server_restarted")
            self.cleanup()
        except BaseException:
            self.stop()
            raise

    def _close_open(self, reason):
        with self.engine.begin() as conn:
            conn.execute(
                update(t.preview)
                .where(t.preview.c.install_id == self.install_id, t.preview.c.status.in_(OPEN))
                .values(status="closed", reason=reason, closed_at=func.clock_timestamp())
            )

    def finish(self, identifier, status, reason):
        self.previews.revoke(identifier)
        resource = self.active.get(identifier)
        if resource is not None:
            resource.close()
            del self.active[identifier]
        with self.engine.begin() as conn:
            conn.execute(
                update(t.preview)
                .where(
                    t.preview.c.id == identifier,
                    t.preview.c.install_id == self.install_id,
                    t.preview.c.status.in_(OPEN),
                )
                .values(status=status, reason=reason, closed_at=func.clock_timestamp())
            )

    def tick(self):
        with self.engine.connect() as conn:
            rows = conn.execute(
                select(t.preview).where(
                    t.preview.c.install_id == self.install_id,
                    (t.preview.c.status.in_(OPEN)) | (t.preview.c.id.in_(tuple(self.active))),
                )
            ).all()
            invalid = tuple(row.id for row in rows if not still_allowed(conn, row))
        for identifier in invalid:
            self.finish(identifier, "closed", "not_allowed")
        with self.engine.begin() as conn:
            row = conn.execute(
                select(t.preview)
                .where(t.preview.c.install_id == self.install_id, t.preview.c.status == "requested")
                .order_by(t.preview.c.created_at, t.preview.c.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            ).first()
            if row is None:
                return
            if not still_allowed(conn, row):
                conn.execute(
                    update(t.preview)
                    .where(t.preview.c.id == row.id)
                    .values(status="closed", reason="not_allowed", closed_at=func.clock_timestamp())
                )
                return
            conn.execute(update(t.preview).where(t.preview.c.id == row.id).values(status="building"))
        try:
            resource = self.build(row)
            self.active[row.id] = resource
            if resource.commit_sha != row.commit_sha:
                raise DesignRejected("source_changed")
            with self.engine.begin() as conn:
                current = conn.execute(
                    select(t.preview).where(t.preview.c.id == row.id).with_for_update()
                ).one()
                allowed = current.status == "building" and still_allowed(conn, current)
                if allowed:
                    self.previews.register(
                        row.id,
                        PreviewScope(
                            project_id=row.project_id,
                            request_id=row.request_id,
                            attempt_id=row.id,
                            snapshot_digest=row.source_digest,
                            fixture_digest=str(row.gate_revision),
                        ),
                        row.expires_at,
                        resource.socket_path,
                        row.token_digest,
                    )
                    conn.execute(update(t.preview).where(t.preview.c.id == row.id).values(status="ready"))
            if not allowed:
                self.finish(row.id, "closed", "not_allowed")
        except Exception as error:
            code = error.code if isinstance(error, DesignRejected) else "preview_build_failed"
            self.finish(row.id, "failed", code)

    def stop(self):
        if self.guard is None:
            return
        try:
            for identifier in tuple(self.active):
                self.finish(identifier, "closed", "server_stopped")
            self._close_open("server_stopped")
            self.cleanup()
        finally:
            if self.guard is not None:
                self.guard.execute(
                    text("SELECT pg_advisory_unlock(hashtextextended(:key, 0))"),
                    {"key": "preview-server:" + self.install_id},
                )
                self.guard.close()
                self.guard = None


class Builder:
    def __init__(self, engine: Engine, settings: Settings):
        assert settings.preview_install_id is not None
        self.engine, self.settings = engine, settings
        self.docker = Docker(settings.preview_install_id)

    def cleanup(self):
        for kind, command in (
            ("container", ("rm", "-f", "-v")),
            ("network", ("network", "rm")),
            ("volume", ("volume", "rm")),
        ):
            for identifier in self.docker.owned(kind):
                self.docker.run(*command, identifier)

    def _source(self, row):
        return rebuild_source(self.engine, self.settings, row)

    def __call__(self, row):
        deadline = time.monotonic() + 600

        def remaining():
            value = deadline - time.monotonic()
            if value <= 0:
                raise DesignRejected("preview_build_timeout")
            return value

        clone, config, sha = self._source(row)
        stack = ExitStack()
        try:
            grant = Grant(
                install_id=self.docker.install_id,
                attempt_id=row.id,
                request_id=row.request_id,
                generation=1,
                policy_epoch=0,
                writable=False,
            )
            snapshot, temporary = snapshot_commit(self.docker, clone, sha, grant, deadline_s=remaining())
            stack.callback(temporary.cleanup)
            stack.callback(remove_snapshot, self.docker, snapshot)
            installed = dependencies_installer(self.settings, row.request_id)(
                self.docker, snapshot, deadline_s=remaining()
            )
            network = "preview-" + uuid4().hex
            network_id = NetworkPool().create(self.docker, network, internal=True, labels={"preview": row.id})
            stack.callback(self.docker.run, "network", "rm", network_id)
            env = dict(config.states["success"].env) if "success" in config.states else {}
            stack.enter_context(
                AppServer(
                    self.docker,
                    config,
                    snapshot,
                    env=env,
                    network=network,
                    image=node_image(self.docker),
                    limits=Limits(),
                    deadline_s=remaining(),
                    dependencies=installed,
                )
            )
            sockets = temporary_path(self.settings.data_dir) / "pv"
            sockets.mkdir(parents=True, exist_ok=True, mode=0o700)
            directory = stack.enter_context(tempfile.TemporaryDirectory(dir=sockets, prefix="pv-"))
            relay = PreviewRelay(
                self.docker,
                network,
                "app.internal",
                config.port,
                Path(os.path.relpath(directory)),
                {"preview": row.id},
            )
            stack.callback(relay.close)
            relay.start()
            return SimpleNamespace(commit_sha=sha, socket_path=relay.socket_path, close=stack.close)
        except BaseException:
            stack.close()
            raise


def preview_port(environ: dict[str, str]) -> int:
    try:
        port = int(environ.get("YUCREW_PREVIEW_PORT", "8102"))
    except ValueError:
        raise ValueError("preview_port_invalid") from None
    if not 1 <= port <= 65535:
        raise ValueError("preview_port_invalid")
    return port


def main() -> None:
    settings = Settings.from_env(os.environ)
    if settings.preview_install_id is None:
        raise SystemExit("preview_disabled")
    install_id = settings.preview_install_id
    from aegisflow.effective_settings import effective, mark_applied, run_revision

    engine = make_engine(settings.database_url)
    with engine.begin() as conn:
        while True:
            before = run_revision(conn)
            resolved = effective(conn, settings)
            revision = run_revision(conn)
            if before == revision:
                settings = resolved
                break
        mark_applied(conn, "preview", revision)
    builder = Builder(engine, settings)
    server = PreviewServer(engine, install_id, build=builder, cleanup=builder.cleanup)
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, stop)
    gateway = uvicorn.Server(
        uvicorn.Config(
            preview_app(server.previews),
            host="127.0.0.1",
            port=preview_port(dict(os.environ)),
            access_log=False,
            log_level="warning",
        )
    )
    thread = threading.Thread(target=gateway.run, daemon=True)
    checked_at = time.monotonic()
    try:
        server.start()
        thread.start()
        while not stopping and thread.is_alive():
            if time.monotonic() - checked_at >= 5:
                checked_at = time.monotonic()
                with engine.connect() as conn:
                    if run_revision(conn) != revision:
                        stopping = True
                        break
            try:
                server.tick()
            except Exception:
                log.error("preview_loop_failed")
            time.sleep(1)
    finally:
        gateway.should_exit = True
        if thread.ident is not None:
            thread.join(timeout=10)
        server.stop()
        engine.dispose()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("preview_server_failed") from None
