"""Máy chủ cục bộ dành cho kiểm thử."""

import argparse
import asyncio
import json
import os
import signal
import socket
import tempfile
import threading
import time
from collections.abc import Callable
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import uvicorn
from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, Response
from starlette.types import Message, Receive, Scope, Send

from aegisflow.api.app import create_app
from aegisflow.api.blobs import BlobStore
from aegisflow.context import agent_versions
from aegisflow.context.agent_bundle import Bundle
from aegisflow.db import tables
from aegisflow.db.engine import make_engine
from aegisflow.db.migrate import migrate
from aegisflow.evaluation.release import load_matrix
from aegisflow.evaluation.release_state import Host
from aegisflow.events import append_event
from aegisflow.execution.fake import drain
from aegisflow.ops import store
from aegisflow.settings import Settings, is_loopback
from aegisflow.testing.faults import (
    accounts_on,
    bootstrap_done,
    budget_fault,
    cli_report_ready,
    lessons_learnt,
    library_given,
    library_repository,
    quota_wait,
    release_ready,
    repository_connected,
    reversed_events,
)
from aegisflow.testing.faults import reset as seed_reset


def _seed_portfolio(engine: Any, bundle: Bundle | None = None) -> None:
    with engine.begin() as conn:
        if bundle is not None:
            agent_versions.save(conn, bundle, "installed", bundle.version)
        request = dict(
            conn.execute(select(tables.request).where(tables.request.c.id == "fixture-sandbox-1-request"))
            .mappings()
            .one()
        )
        request.update(project_id="fixture-reading", id="fixture-reading-1-request")
        conn.execute(insert(tables.request).values(**request))
        run = dict(
            conn.execute(select(tables.stage_run).where(tables.stage_run.c.id == "fixture-sandbox-2-gate-0"))
            .mappings()
            .one()
        )
        run.pop("seq")
        run.update(project_id="fixture-reading", request_id=request["id"], id="fixture-reading-1-gate-0")
        conn.execute(insert(tables.stage_run).values(**run))
        gate = dict(
            conn.execute(select(tables.gate).where(tables.gate.c.gate_run_id == "fixture-sandbox-2-gate-0"))
            .mappings()
            .one()
        )
        gate.update(
            project_id="fixture-reading", request_id=request["id"], gate_run_id="fixture-reading-1-gate-0"
        )
        conn.execute(insert(tables.gate).values(**gate))


def _seed_skill_search(engine: Any, data_dir: Path) -> None:
    from aegisflow.skills_import.unpack import SourceFile, _canonical

    digest = BlobStore(data_dir).write(_canonical((SourceFile(path="SKILL.md", data=b"Test guidance.\n"),)))
    candidate = {
        "id": "candidate",
        "kind": "skill",
        "name": "testing-guide",
        "summary": "Useful guidance for tests.",
        "source": {
            "url": "https://github.com/example/repo",
            "owner": "example",
            "repo": "repo",
            "path": "",
            "commit": "a" * 40,
            "official": False,
        },
        "stars": None,
        "license": None,
        "updatedAt": None,
        "bytes": 15,
        "recommended": False,
        "digest": digest,
        "findings": [],
        "parts": [],
    }
    ticket = {
        "candidateId": "candidate",
        "kind": "skill",
        "verdict": "use",
        "reason": "Useful guidance for tests.",
        "stages": [],
        "outsideStages": None,
        "when": [],
        "overlaps": [],
        "findings": [],
        "dangerous": False,
        "parts": [],
    }
    with engine.begin() as conn:
        conn.execute(
            insert(tables.skill_search).values(
                id="fixture-skill-search",
                input={"kind": "need", "text": "testing"},
                state="ready",
                candidates=[candidate],
                ticket=ticket,
                created_by="fixture-owner",
            )
        )


def _operation(path: str) -> str | None:
    parts = path.removeprefix("/api/v1/projects/").split("/")
    return parts[2] if len(parts) >= 3 and parts[1] == "commands" else None


def _command_operation(path: str) -> str | None:
    parts = path.removeprefix("/api/v1/projects/").split("/")
    if len(parts) < 2:
        return None
    resource = parts[1]
    if resource == "repositories":
        if len(parts) == 2:
            return "repository_register"
        if parts[2] == "check":
            return "repository_check"
        return "repository_" + parts[3].replace("-", "_") if len(parts) >= 4 else None
    if resource == "requests":
        if len(parts) == 2:
            return "create"
        if len(parts) >= 4 and parts[3] == "approvals":
            return "decide"
        if len(parts) >= 3 and parts[2] == "close-pr":
            return "close-pr"
        if len(parts) >= 4 and parts[3] in {"pause", "resume", "cancel"}:
            return "control"
    if resource == "tasks" and len(parts) >= 4 and parts[3] == "retry":
        return "retry"
    return None


async def _body(receive: Receive) -> bytes:
    chunks: list[bytes] = []
    while True:
        message = await receive()
        if message["type"] != "http.request":
            continue
        chunks.append(message.get("body", b""))
        if not message.get("more_body", False):
            return b"".join(chunks)


def _replay(body: bytes) -> Receive:
    sent = False

    async def receive() -> Message:
        nonlocal sent
        if sent:
            await asyncio.sleep(3600)
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    return receive


class FaultWrapper:
    def __init__(self, app: Any, settings: Settings, engine: Any):
        self.app, self.settings, self.engine = app, settings, engine
        self.fault: str | None = None
        self.release_host: Host = app.state.release_host
        self.pending: tuple[Scope, bytes, str] | None = None
        self.pending_looks = 0
        self._hub_wake: Callable[[], None] | None = None

    def clear_faults(self) -> None:
        if self._hub_wake is not None:
            self.app.state.hub.wake = self._hub_wake
        self._hub_wake = None
        self.fault = None
        self.pending = None
        self.pending_looks = 0
        self.app.state.settings = self.settings
        self.app.state.release_host = self.release_host
        (self.settings.data_dir / "test-restore-key").unlink(missing_ok=True)

    async def _command_response(self, scope: Scope, body: bytes, send: Send) -> None:
        messages: list[Message] = []

        async def collect(message: Message) -> None:
            messages.append(message)

        await self.app(scope, _replay(body), collect)
        status = next(
            (int(item["status"]) for item in messages if item["type"] == "http.response.start"), 500
        )
        repository = scope["path"].startswith("/api/v1/projects/") and "/repositories" in scope["path"]
        if repository and 200 <= status < 300:
            await run_in_threadpool(drain, self.engine, BlobStore(self.settings.data_dir))
        if self.fault == "drop":
            self.fault = None
            await Response(status_code=502, content=b"")(scope, _replay(b""), send)
            return
        for item in messages:
            await send(item)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path, method = scope["path"], scope["method"]
        if path == "/__test__/reset" and method == "POST":
            await _body(receive)
            self.clear_faults()
            password = await run_in_threadpool(seed_reset, self.engine, self.settings.data_dir)
            await run_in_threadpool(_seed_portfolio, self.engine, self.app.state.agent_bundle)
            await JSONResponse(
                {
                    "password": password,
                    "projectId": "fixture-workspace",
                    "foreignProjectId": "fixture-sandbox",
                }
            )(scope, _replay(b""), send)
            return
        if path == "/__test__/fault" and method == "POST":
            try:
                data = json.loads((await _body(receive)).decode())
                kind = data.get("kind")
            except (ValueError, UnicodeDecodeError):
                data, kind = {}, None
            if kind not in {
                "drop",
                "pending",
                "gap",
                "reversed",
                "notify_off",
                "worker_silent",
                "quota_wait",
                "accounts_on",
                "cli_report_ready",
                "repository_connected",
                "request_budget",
                "usage_unknown",
                "bootstrap_done",
                "release_ready",
                "lessons_learnt",
                "library_repository",
                "library_given",
                "system_report",
                "system_stale",
                "system_managed",
                "system_restored",
                "skill_ready",
            }:
                response = JSONResponse(
                    {"code": "invalid_fault", "message": "Unknown fault", "trace_id": "test"}, status_code=422
                )
            elif kind in {"request_budget", "usage_unknown"}:
                request_id, limit = data.get("requestId"), data.get("tokenLimit")
                valid = isinstance(request_id, str) and bool(request_id)
                if kind == "request_budget":
                    valid = valid and type(limit) is int and 0 < limit <= 9223372036854775807
                if valid and isinstance(request_id, str):
                    valid = await run_in_threadpool(
                        budget_fault, self.engine, kind, request_id, limit, self.settings.budget_policy()
                    )
                response = (
                    JSONResponse({"kind": kind})
                    if valid
                    else JSONResponse(
                        {"code": "invalid_fault", "message": "Invalid fault", "trace_id": "test"},
                        status_code=422,
                    )
                )
            elif kind == "quota_wait":
                request_id = data.get("requestId")
                valid = isinstance(request_id, str) and bool(request_id)
                if valid and isinstance(request_id, str):
                    valid = await run_in_threadpool(
                        quota_wait,
                        self.engine,
                        self.settings.data_dir,
                        request_id,
                        self.app.state.agent_bundle.version if self.app.state.agent_bundle else None,
                    )
                response = (
                    JSONResponse({"kind": kind})
                    if valid
                    else JSONResponse(
                        {"code": "invalid_fault", "message": "Invalid fault", "trace_id": "test"},
                        status_code=422,
                    )
                )
            elif kind == "accounts_on":
                await run_in_threadpool(accounts_on, self.engine)
                self.app.state.settings = self.settings.model_copy(update={"execution": "claude"})
                response = JSONResponse({"kind": kind})
            elif kind == "cli_report_ready":
                await run_in_threadpool(cli_report_ready, self.engine)
                response = JSONResponse({"kind": kind})
            elif kind == "repository_connected":
                project_id, url = data.get("projectId"), data.get("url")
                valid = (
                    isinstance(project_id, str)
                    and isinstance(url, str)
                    and await run_in_threadpool(repository_connected, self.engine, project_id, url)
                )
                response = JSONResponse(
                    {"kind": kind} if valid else {"code": "invalid_fault"}, 200 if valid else 422
                )
            elif kind == "release_ready":
                state = self.app.state
                commit = await run_in_threadpool(
                    release_ready,
                    self.engine,
                    load_matrix(state.evals_root / "evals/release/matrix.yaml"),
                    self.release_host.profile,
                )
                state.release_host = Host(profile=self.release_host.profile, commit=commit)
                response = JSONResponse({"kind": kind})
            elif kind == "bootstrap_done":
                intent_id = await run_in_threadpool(bootstrap_done, self.engine)
                response = JSONResponse({"kind": kind, "intentId": intent_id})
            elif kind == "lessons_learnt":
                project_id, request_id = data.get("projectId"), None
                if isinstance(project_id, str):
                    request_id = await run_in_threadpool(
                        lessons_learnt,
                        self.engine,
                        self.settings.data_dir,
                        project_id,
                        self.app.state.registry,
                    )
                response = JSONResponse(
                    {"kind": kind, "requestId": request_id}
                    if request_id
                    else {"code": "invalid_fault", "message": "Unknown project", "trace_id": "test"},
                    status_code=200 if request_id else 422,
                )
            elif kind == "library_repository":
                project_id, bundle = data.get("projectId"), self.app.state.agent_bundle
                valid = isinstance(project_id, str) and await run_in_threadpool(
                    library_repository,
                    self.engine,
                    self.settings.data_dir,
                    project_id,
                    bundle.version if bundle else None,
                )
                response = JSONResponse(
                    {"kind": kind} if valid else {"code": "invalid_fault"}, 200 if valid else 422
                )
            elif kind == "library_given":
                request_id = data.get("requestId")
                run_id = (
                    await run_in_threadpool(library_given, self.engine, request_id)
                    if isinstance(request_id, str)
                    else None
                )
                response = JSONResponse(
                    {"kind": kind, "runId": run_id} if run_id else {"code": "invalid_fault"},
                    200 if run_id else 422,
                )
            elif kind == "skill_ready":
                await run_in_threadpool(_seed_skill_search, self.engine, self.settings.data_dir)
                response = JSONResponse({"kind": kind})
            elif kind == "system_report":
                now = datetime.now(UTC)
                with self.engine.begin() as conn:
                    store.write_status(
                        conn,
                        {
                            "install": {"kind": "compose", "canManage": True},
                            "services": [
                                {"id": "worker", "state": "running"},
                                {"id": "preview", "state": "stopped"},
                            ],
                        },
                        now,
                    )
                    store.ask(
                        conn,
                        "fixture-system-command",
                        "start",
                        "preview",
                        "now",
                        {},
                        "fixture-system-key",
                        "fixture-owner",
                        now,
                    )
                response = JSONResponse({"kind": kind})
            elif kind == "system_stale":
                with self.engine.begin() as conn:
                    conn.execute(
                        update(tables.system_status).values(
                            checked_at=datetime.now(UTC) - timedelta(seconds=61)
                        )
                    )
                response = JSONResponse({"kind": kind})
            elif kind == "system_managed":
                now = datetime.now(UTC)
                with self.engine.begin() as conn:
                    store.write_status(conn, {"install": {"kind": "compose", "canManage": True}}, now)
                response = JSONResponse({"kind": kind})
            elif kind == "system_restored":
                now = datetime.now(UTC)
                key_file = self.settings.data_dir / "test-restore-key"
                key_file.parent.mkdir(parents=True, exist_ok=True)
                key_file.write_text("test-only key marker\n", encoding="utf-8")
                key_file.chmod(0o600)
                self.app.state.settings = self.settings.model_copy(update={"key_file": key_file})
                with self.engine.begin() as conn:
                    if conn.scalar(select(tables.service_state.c.singleton)) is None:
                        conn.execute(
                            insert(tables.service_state).values(
                                singleton=True, paused=True, pause_reason="restored"
                            )
                        )
                    else:
                        conn.execute(
                            update(tables.service_state)
                            .where(tables.service_state.c.singleton.is_(True))
                            .values(paused=True, pause_reason="restored")
                        )
                    store.write_status(
                        conn,
                        {"install": {"kind": "compose", "canManage": True}, "services": []},
                        now,
                    )
                response = JSONResponse({"kind": kind})
            elif kind == "worker_silent":
                with self.engine.begin() as conn:
                    conn.execute(
                        update(tables.worker_heartbeat).values(
                            seen_at=func.clock_timestamp() - text("interval '61 seconds'")
                        )
                    )
                response = JSONResponse({"kind": kind})
            elif kind == "reversed":
                project_id = data.get("projectId")
                valid = isinstance(project_id, str) and await run_in_threadpool(
                    reversed_events, self.engine, project_id
                )
                response = JSONResponse(
                    {"kind": kind}
                    if valid
                    else {"code": "invalid_fault", "message": "Unknown project", "trace_id": "test"},
                    status_code=200 if valid else 422,
                )
            elif kind == "gap":
                project_id = data.get("projectId")
                if not isinstance(project_id, str):
                    response = JSONResponse(
                        {"code": "invalid_fault", "message": "Unknown project", "trace_id": "test"},
                        status_code=422,
                    )
                else:
                    with self.engine.begin() as conn:
                        conn.execute(
                            update(tables.stream_counter)
                            .where(tables.stream_counter.c.project_id == project_id)
                            .values(last_seq=tables.stream_counter.c.last_seq + 1)
                        )
                        append_event(conn, project_id, "test", {"fault": "gap"}, actor_id=None)
                    response = JSONResponse({"kind": kind})
            else:
                self.fault = kind
                if kind == "notify_off" and self._hub_wake is None:
                    self._hub_wake = self.app.state.hub.wake
                    self.app.state.hub.wake = lambda: None
                response = JSONResponse({"kind": kind})
            await response(scope, _replay(b""), send)
            return
        if method == "GET" and _operation(path) is not None and self.pending is not None:
            pending_scope, pending_body, pending_url = self.pending
            if path == pending_url:
                self.pending_looks += 1
                if self.pending_looks == 1:
                    await JSONResponse({"kind": "pending", "status_url": pending_url}, status_code=202)(
                        scope, _replay(b""), send
                    )
                else:
                    self.pending = None
                    await self._command_response(pending_scope, pending_body, send)
                return
        command = method == "POST" and path.startswith("/api/v1/projects/") and "/commands/" not in path
        if command and self.fault == "pending" and _command_operation(path) is not None:
            body = await _body(receive)
            headers = dict(scope.get("headers", ()))
            key = headers.get(b"idempotency-key", b"").decode()
            project_id = path.split("/")[4]
            operation = _command_operation(path)
            pending_url = f"/api/v1/projects/{project_id}/commands/{operation}/{key}"
            self.pending = (dict(scope), body, pending_url)
            self.pending_looks = 0
            await JSONResponse({"kind": "pending", "status_url": pending_url}, status_code=202)(
                scope, _replay(b""), send
            )
            return
        if command and ("/repositories" in path or self.fault == "drop"):
            await self._command_response(scope, await _body(receive), send)
            return
        await self.app(scope, receive, send)


def wrap_app(app: Any, settings: Settings, engine: Any) -> FaultWrapper:
    wrapper = FaultWrapper(app, settings, engine)
    app.state.hub = app.state.event_hub
    return wrapper


def valid_test_database(url: str) -> bool:
    try:
        parsed = make_url(url)
        return (
            parsed.drivername == "postgresql+psycopg"
            and parsed.host is not None
            and is_loopback(parsed.host)
            and parsed.database == "aegisflow_test"
            and not ({"dbname", "service", "host", "hostaddr"} & parsed.query.keys())
        )
    except ArgumentError:
        return False


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--console-origin")
    parser.add_argument("--data-dir", type=Path)
    args = parser.parse_args()
    url = os.environ.get("YUCREW_TEST_DATABASE_URL", "")
    valid = valid_test_database(url)
    if not valid:
        print("invalid_test_database")
        return 2
    engine = make_engine(url)
    sock: socket.socket | None = None
    try:
        directory = nullcontext(args.data_dir) if args.data_dir else tempfile.TemporaryDirectory()
        with directory as temporary:
            settings = Settings(
                database_url=url,
                data_dir=Path(temporary),
                bind_port=args.port,
                console_origin=args.console_origin or f"https://127.0.0.1:{args.port}",
            )
            with engine.begin() as conn:
                migrate(conn)
                # Khóa hộp của lần chạy trước không khớp thư mục dữ liệu mới; worker tự ghi khóa mới.
                conn.execute(delete(tables.runtime_box_key))
            app = create_app(settings, engine)
            sock = socket.socket()
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", args.port))
            sock.listen(128)
            server = uvicorn.Server(
                uvicorn.Config(
                    wrap_app(app, settings, engine), log_level="error", timeout_graceful_shutdown=3
                )
            )
            thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
            thread.start()
            deadline = time.monotonic() + 10
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.01)
            if not server.started:
                return 1
            print("ready", flush=True)

            def terminate(signum: int, frame: object) -> None:
                server.should_exit = True

            signal.signal(signal.SIGTERM, terminate)
            signal.signal(signal.SIGINT, terminate)
            while thread.is_alive() and not server.should_exit:
                time.sleep(0.1)
            thread.join(timeout=5)
            return 0 if not thread.is_alive() else 1
    finally:
        if sock is not None:
            sock.close()
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
