"""Đo độ trễ K03 trên một cơ sở dữ liệu PostgreSQL thật."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import platform
import queue
import re
import socket
import tempfile
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import median

import httpx
import uvicorn
from sqlalchemy import Connection, Engine, event, func, insert, select, text
from sqlalchemy.engine import make_url

from aegisflow.admin.backup import create_backup, verify_backup
from aegisflow.admin.restore import restore
from aegisflow.api.app import create_app
from aegisflow.api.blobs import BlobStore
from aegisflow.db import tables
from aegisflow.db.engine import etag_of, make_engine
from aegisflow.events import append_event
from aegisflow.orchestration.cli_scope import enabled_clis, gate_scope
from aegisflow.orchestration.registry import load_registry
from aegisflow.settings import Settings, is_loopback

ROOT = Path(__file__).resolve().parents[2]
TEST_DATABASE = "aegisflow_test"
TARGETS = {
    "snapshot": (500.0, "ms"),
    "approval": (500.0, "ms"),
    "event": (2.0, "s"),
    "restore": (2.0 * 3600, "s"),
}
TARGET_TEXT = {"snapshot": "500 ms", "approval": "500 ms", "event": "2 s", "restore": "2 h"}


def _valid_url(value: str) -> bool:
    try:
        url = make_url(value)
        return (
            url.drivername == "postgresql+psycopg"
            and is_loopback(url.host or "")
            and url.database == TEST_DATABASE
            and not ({"dbname", "service"} & url.query.keys())
        )
    except Exception:
        return False


def _reset(engine: Engine) -> None:
    names = ", ".join(f'"{table.name}"' for table in tables.metadata.sorted_tables)
    with engine.begin() as connection:
        connection.execute(text(f"TRUNCATE {names} RESTART IDENTITY CASCADE"))


def _insert_data(
    engine: Engine, data_dir: Path, request_count: int, event_count: int
) -> tuple[str, str, str]:
    registry = load_registry(ROOT)
    workflow = registry.workflows["small-change"]
    stage_id = workflow.planning[0]
    gate_stage = next(stage for stage in workflow.planning if registry.stages[stage].kind == "gate")
    now = datetime.now(UTC)
    actor_id = uuid.uuid4().hex
    project_ids = (uuid.uuid4().hex, uuid.uuid4().hex)
    password = uuid.uuid4().hex + uuid.uuid4().hex
    from argon2 import PasswordHasher

    blob_store = BlobStore(data_dir)
    with engine.begin() as connection:
        connection.execute(insert(tables.actor).values(id=actor_id, kind="owner", name="benchmark-owner"))
        connection.execute(
            insert(tables.owner_credential).values(
                actor_id=actor_id,
                password_hash=PasswordHasher().hash(password),
                recovery_hash=PasswordHasher().hash(uuid.uuid4().hex),
            )
        )
        projects = [
            {"id": project_id, "name": f"benchmark-{index}"} for index, project_id in enumerate(project_ids)
        ]
        connection.execute(insert(tables.project), projects)
        connection.execute(
            insert(tables.project_member), [{"project_id": p, "actor_id": actor_id} for p in project_ids]
        )
        connection.execute(
            insert(tables.stream_counter), [{"project_id": p, "last_seq": event_count} for p in project_ids]
        )

        requests: list[dict[str, object]] = []
        open_count = max(1, round(request_count * 0.05))
        for project_id in project_ids:
            for position in range(request_count):
                request_id = uuid.uuid4().hex
                opened = position >= request_count - open_count
                requests.append(
                    {
                        "project_id": project_id,
                        "id": request_id,
                        "key": f"REQ-{position + 1:05d}",
                        "title": "Benchmark request",
                        "workflow": "small-change",
                        "status": "waiting_approval" if opened else "merged",
                        "previous_status": "planning" if opened else "running",
                        "revision": 1,
                        "current_stage_id": gate_stage if opened else None,
                        "created_at": now - timedelta(seconds=request_count - position),
                        "updated_at": now - timedelta(seconds=request_count - position),
                    }
                )
        connection.execute(insert(tables.request), requests)

        bindings = []
        operations = []
        for project_id in project_ids:
            repository_id = uuid.uuid4().hex
            connection.execute(
                insert(tables.repository_profile).values(project_id=project_id, ref=repository_id)
            )
            bindings.append(
                {
                    "project_id": project_id,
                    "id": repository_id,
                    "url": "https://github.com/example/repo",
                    "identity": f"example/repo-{project_id}",
                    "default_branch": "main",
                    "profile_ref": repository_id,
                    "permissions": {"can_read": True},
                    "permission_revision": 1,
                    "epoch": 0,
                    "revision": 1,
                    "status": "registered",
                }
            )
            for _ in range(500):
                operations.append(
                    {
                        "project_id": project_id,
                        "id": uuid.uuid4().hex,
                        "repository_id": repository_id,
                        "action": "sync",
                        "status": "succeeded",
                        "epoch": 0,
                        "retry_eligible": False,
                    }
                )
        connection.execute(insert(tables.repository_binding), bindings)
        connection.execute(insert(tables.repository_operation), operations)

        events = []
        for project_id in project_ids:
            events.extend(
                {
                    "project_id": project_id,
                    "stream_seq": seq,
                    "schema_version": "1",
                    "type": "benchmark",
                    "payload": {"actor": "owner", "ordinal": seq},
                    "actor_id": actor_id,
                    "created_at": now - timedelta(seconds=event_count - seq),
                }
                for seq in range(1, event_count + 1)
            )
        connection.execute(insert(tables.event), events)

        open_rows = [row for row in requests if row["status"] == "waiting_approval"]
        for task_number, row in enumerate(open_rows, 1):
            project_id, request_id = str(row["project_id"]), str(row["id"])
            task_id, source_run, attempt_id, artifact_id, gate_run = (uuid.uuid4().hex for _ in range(5))
            digest = uuid.uuid4().hex + uuid.uuid4().hex
            payload = {"tasks": [{"key": "TASK-1", "depends_on": []}]}
            blob = json.dumps(payload, separators=(",", ":")).encode()
            blob_sha = blob_store.write(blob)
            connection.execute(
                insert(tables.task).values(
                    project_id=project_id,
                    id=task_id,
                    request_id=request_id,
                    key=f"TASK-{task_number}",
                    title="Benchmark task",
                    status="planned",
                    revision=1,
                    token_estimate=1000,
                )
            )
            connection.execute(
                insert(tables.stage_run).values(
                    project_id=project_id,
                    id=source_run,
                    request_id=request_id,
                    stage_id=stage_id,
                    scope="request",
                    revision=1,
                    status="succeeded",
                )
            )
            connection.execute(
                insert(tables.attempt).values(
                    project_id=project_id,
                    id=attempt_id,
                    stage_run_id=source_run,
                    request_id=request_id,
                    generation=1,
                    policy_epoch=1,
                    ended_at=now,
                )
            )
            connection.execute(
                insert(tables.artifact).values(
                    project_id=project_id,
                    id=artifact_id,
                    request_id=request_id,
                    task_id=None,
                    stage_run_id=source_run,
                    attempt_id=attempt_id,
                    kind="plan",
                    schema_version=1,
                    scope="request",
                    base_sha="a" * 40,
                    snapshot_id="benchmark",
                    sha256=uuid.uuid4().hex + uuid.uuid4().hex,
                    blob_sha256=blob_sha,
                    size_bytes=len(blob),
                    media_type="application/json",
                    content=payload,
                    producer="benchmark",
                )
            )
            connection.execute(
                insert(tables.plan).values(
                    project_id=project_id,
                    request_id=request_id,
                    version=1,
                    digest=digest,
                    payload=payload,
                    artifact_id=artifact_id,
                )
            )
            connection.execute(
                insert(tables.stage_run).values(
                    project_id=project_id,
                    id=gate_run,
                    request_id=request_id,
                    stage_id=gate_stage,
                    scope="request",
                    revision=1,
                    status="waiting_approval",
                )
            )
            connection.execute(
                insert(tables.gate).values(
                    project_id=project_id,
                    gate_run_id=gate_run,
                    request_id=request_id,
                    kind="plan",
                    target_revision=1,
                    revision=1,
                    digest=digest,
                    blockers=[],
                )
            )
        connection.execute(text("ANALYZE"))
    return project_ids[0], actor_id, password


def _insert_plan(connection: Connection, store: BlobStore, project_id: str, request_id: str, digest: str):
    """Plan mà cổng duyệt trỏ tới; duyệt plan ghi kèm các CLI được dùng nên cần dòng này."""
    source_run, attempt_id, artifact_id = (uuid.uuid4().hex for _ in range(3))
    payload = {"tasks": [{"key": "TASK-1", "depends_on": []}]}
    blob = json.dumps(payload, separators=(",", ":")).encode()
    connection.execute(
        insert(tables.stage_run).values(
            project_id=project_id,
            id=source_run,
            request_id=request_id,
            stage_id=load_registry(ROOT).workflows["small-change"].planning[0],
            scope="request",
            revision=1,
            status="succeeded",
        )
    )
    connection.execute(
        insert(tables.attempt).values(
            project_id=project_id,
            id=attempt_id,
            stage_run_id=source_run,
            request_id=request_id,
            generation=1,
            policy_epoch=1,
            ended_at=datetime.now(UTC),
        )
    )
    connection.execute(
        insert(tables.artifact).values(
            project_id=project_id,
            id=artifact_id,
            request_id=request_id,
            stage_run_id=source_run,
            attempt_id=attempt_id,
            kind="plan",
            schema_version=1,
            scope="request",
            base_sha="a" * 40,
            snapshot_id="benchmark",
            sha256=digest,
            blob_sha256=store.write(blob),
            size_bytes=len(blob),
            media_type="application/json",
            content=payload,
            producer="benchmark",
        )
    )
    return connection.execute(
        insert(tables.plan)
        .values(
            project_id=project_id,
            request_id=request_id,
            version=1,
            digest=digest,
            payload=payload,
            artifact_id=artifact_id,
        )
        .returning(tables.plan)
    ).one()


def _start_server(engine: Engine, data_dir: Path, port: int) -> tuple[uvicorn.Server, threading.Thread]:
    origin = f"https://127.0.0.1:{port}"
    settings = Settings(
        database_url=engine.url.render_as_string(hide_password=False),
        data_dir=data_dir,
        console_origin=origin,
        bind_port=port,
    )
    app = create_app(settings, engine)
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_config=None, access_log=False)
    )
    server.install_signal_handlers = lambda: None

    def run_server() -> None:
        with contextlib.redirect_stderr(io.StringIO()):
            server.run()

    thread = threading.Thread(target=run_server, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.01)
    if not server.started:
        raise RuntimeError("benchmark server did not start")
    return server, thread


def _percentiles(values: list[float]) -> tuple[float, float, float]:
    ordered = sorted(values)
    return median(ordered), ordered[max(0, int(len(ordered) * 0.95) - 1)], max(ordered)


def _captured_selects(engine: Engine, action):
    statements: list[tuple[str, object]] = []

    def capture(_conn, _cursor, statement, parameters, _context, _executemany):
        if statement.lstrip().upper().startswith(("SELECT", "WITH")):
            statements.append((statement, parameters))

    event.listen(engine, "before_cursor_execute", capture)
    try:
        start = len(statements)
        result = action()
        return result, statements[start:]
    finally:
        event.remove(engine, "before_cursor_execute", capture)


def _pick(statements: list[tuple[str, object]], needle: str) -> tuple[str, object]:
    for statement in reversed(statements):
        if needle.lower() in statement[0].lower():
            return statement
    raise RuntimeError(f"route SQL not captured: {needle}")


def _raise(response: httpx.Response) -> None:
    if response.is_error:
        raise RuntimeError(f"http {response.status_code}: {response.text[:500]}")


def _explain(engine: Engine, captured: list[tuple[str, object]]) -> list[str]:
    plans = []
    for statement, parameters in captured:
        with engine.connect() as connection:
            rows = (
                connection.exec_driver_sql("EXPLAIN (ANALYZE, BUFFERS) " + statement, parameters)
                .scalars()
                .all()
            )
        plans.append("\n".join(str(row) for row in rows))
    return plans


def _hardware() -> tuple[str, int, str]:
    model = "unknown"
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.lower().startswith("model name"):
                model = line.split(":", 1)[1].strip()
                break
        memory = next(
            line for line in Path("/proc/meminfo").read_text().splitlines() if line.startswith("MemTotal:")
        ).split()[1]
        ram = f"{int(memory) // 1024} MiB"
    except (OSError, StopIteration, ValueError):
        ram = "unknown"
    return model, os.cpu_count() or 1, ram


def _write_markdown(
    path: Path,
    metadata: dict[str, object],
    measurements: dict[str, tuple[float, float, float, int]],
    plans: list[tuple[str, str]],
) -> None:
    lines = [
        "## Số đo tự động",
        "",
        f"- Ngày: {metadata['date']}",
        f"- PostgreSQL: {metadata['postgres']}",
        f"- Python: {metadata['python']}",
        f"- CPU: {metadata['cpu']} ({metadata['cpu_count']} lõi), RAM: {metadata['ram']}",
        f"- Số hàng: {metadata['rows']}",
        "",
        "| Phép đo | p50 | p95 | max | mẫu | Mục tiêu | Kết quả |",
        "|---|---:|---:|---:|---:|---|---|",
    ]
    for name, (p50, p95, maximum, count) in measurements.items():
        target, unit = TARGETS.get(name, (None, "s"))
        passed = target is None or p95 < target
        target_text = TARGET_TEXT.get(name, "—")
        result = "—" if target is None else "đạt" if passed else "chưa đạt"
        row = (
            f"| {name} | {p50:.3f} {unit} | {p95:.3f} {unit} | {maximum:.3f} {unit} | "
            f"{count} | {target_text} | {result} |"
        )
        lines.append(row)
    lines += ["", "### Kế hoạch EXPLAIN", "", "```text"]
    for name, plan in plans:
        safe_plan = re.sub(r"\b[0-9a-f]{32}\b", "<id>", plan)
        lines += [f"-- {name} --", safe_plan]
    lines += ["```", ""]
    document = path.read_text(encoding="utf-8")
    start, end = "<!-- K03-MEASUREMENTS-BEGIN -->", "<!-- K03-MEASUREMENTS-END -->"
    before, rest = document.split(start, 1)
    _, after = rest.split(end, 1)
    path.write_text(before + start + "\n" + "\n".join(lines) + end + after, encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--requests", type=int, default=2000)
    parser.add_argument("--events", type=int, default=20000)
    parser.add_argument("--samples", type=int, default=100)
    parser.add_argument("--markdown", action="store_true")
    args = parser.parse_args(argv)
    url = os.environ.get("YUCREW_TEST_DATABASE_URL", "")
    if not _valid_url(url):
        print("invalid_test_database")
        return 2
    if min(args.requests, args.events, args.samples) < 1:
        parser.error("counts must be positive")
    engine = make_engine(url)
    server = None
    extra_url = None
    try:
        with tempfile.TemporaryDirectory() as temporary:
            data_dir, backup_dir = Path(temporary) / "data", Path(temporary) / "backups"
            _reset(engine)
            project_id, actor_id, password = _insert_data(engine, data_dir, args.requests, args.events)
            with engine.connect() as connection:
                postgres = connection.scalar(text("SELECT version()"))
                counts = {
                    name: connection.scalar(select(func.count()).select_from(table))
                    for name, table in (
                        ("projects", tables.project),
                        ("requests", tables.request),
                        ("events", tables.event),
                        ("repository_operations", tables.repository_operation),
                    )
                }
                last_seq = connection.scalar(
                    select(tables.stream_counter.c.last_seq).where(
                        tables.stream_counter.c.project_id == project_id
                    )
                )
                middle = last_seq // 2
            port = _free_port()
            server, thread = _start_server(engine, data_dir, port)
            origin = f"https://127.0.0.1:{port}"
            base = f"http://127.0.0.1:{port}"
            with httpx.Client(base_url=base, timeout=30, headers={"Origin": origin}) as client:
                login = client.post("/api/v1/session", json={"password": password})
                login.raise_for_status()
                csrf = login.json()["csrfToken"]
                client.headers["Cookie"] = f"__Host-aegisflow={login.cookies.get('__Host-aegisflow')}"
                snapshot_values = []
                captured: dict[str, tuple[str, object]] = {}
                for _ in range(args.samples):
                    started = time.perf_counter()
                    response, sql = _captured_selects(
                        engine, lambda: client.get(f"/api/v1/projects/{project_id}/snapshot")
                    )
                    _raise(response)
                    snapshot_values.append((time.perf_counter() - started) * 1000)
                    captured["snapshot"] = _pick(sql, "FROM request")
                approval_values = []
                for sample_number in range(args.samples):
                    with engine.begin() as connection:
                        request_id, gate_run_id = uuid.uuid4().hex, uuid.uuid4().hex
                        digest = uuid.uuid4().hex + uuid.uuid4().hex
                        connection.execute(
                            insert(tables.request).values(
                                project_id=project_id,
                                id=request_id,
                                key=f"REQ-{args.requests + sample_number + 1}",
                                title="Approval sample",
                                workflow="small-change",
                                status="waiting_approval",
                                current_stage_id=load_registry(ROOT).workflows["small-change"].planning[-1],
                            )
                        )
                        connection.execute(
                            insert(tables.stage_run).values(
                                project_id=project_id,
                                id=gate_run_id,
                                request_id=request_id,
                                stage_id=load_registry(ROOT).workflows["small-change"].planning[-1],
                                scope="request",
                                revision=1,
                                status="waiting_approval",
                            )
                        )
                        latest = _insert_plan(connection, BlobStore(data_dir), project_id, request_id, digest)
                        connection.execute(
                            insert(tables.gate).values(
                                project_id=project_id,
                                gate_run_id=gate_run_id,
                                request_id=request_id,
                                kind="plan",
                                target_revision=1,
                                revision=1,
                                digest=digest,
                                blockers=[],
                                **gate_scope(
                                    connection, load_registry(ROOT), latest, enabled_clis(connection)
                                ),
                            )
                        )
                    body = {
                        "gateRunId": gate_run_id,
                        "gate": "plan",
                        "revision": 1,
                        "digest": digest,
                        "decision": "approve",
                    }
                    started = time.perf_counter()
                    response = client.post(
                        f"/api/v1/projects/{project_id}/requests/{request_id}/approvals",
                        json=body,
                        headers={
                            "X-CSRF-Token": csrf,
                            "Idempotency-Key": uuid.uuid4().hex,
                            "If-Match": etag_of(gate_run_id, 1),
                        },
                    )
                    _raise(response)
                    approval_values.append((time.perf_counter() - started) * 1000)
                event_values = []
                for _ in range(args.samples):
                    with engine.connect() as connection:
                        current = connection.scalar(
                            select(tables.stream_counter.c.last_seq).where(
                                tables.stream_counter.c.project_id == project_id
                            )
                        )
                    received: queue.Queue[tuple[str, float | int]] = queue.Queue()

                    def read_stream(current=current, received=received) -> None:
                        with httpx.Client(
                            base_url=base,
                            timeout=None,
                            headers={"Origin": origin, "Cookie": client.headers["Cookie"]},
                        ) as reader:
                            with reader.stream(
                                "GET", f"/api/v1/projects/{project_id}/events?after={current}"
                            ) as response:
                                received.put(("status", response.status_code))
                                for line in response.iter_lines():
                                    if line.startswith("id: "):
                                        received.put(("event", time.perf_counter()))
                                        return

                    reader = threading.Thread(target=read_stream, daemon=True)
                    reader.start()
                    status, value = received.get(timeout=10)
                    if status != "status" or value != 200:
                        raise RuntimeError(f"http {value}")
                    with engine.begin() as connection:
                        append_event(
                            connection, project_id, "benchmark", {"actor": "owner"}, actor_id=actor_id
                        )
                    committed = time.perf_counter()
                    kind, arrived = received.get(timeout=10)
                    if kind != "event":
                        raise RuntimeError("event stream did not deliver an event")
                    event_values.append(float(arrived) - committed)
                    reader.join(timeout=2)

                def capture_event_stream() -> httpx.Response:
                    with client.stream(
                        "GET", f"/api/v1/projects/{project_id}/events?after={middle}"
                    ) as response:
                        if response.status_code >= 400:
                            raise RuntimeError(f"http {response.status_code}")
                        for line in response.iter_lines():
                            if line.startswith("id: "):
                                break
                    return response

                _, event_sql = _captured_selects(engine, capture_event_stream)
                captured["event"] = _pick(event_sql, "FROM event")
                response, sql = _captured_selects(
                    engine, lambda: client.get(f"/api/v1/projects/{project_id}/requests?limit=50")
                )
                _raise(response)
                captured["request-first"] = _pick(sql, "FROM request")
                # Đi tới khoảng giữa danh sách: trang 2 chưa cho thấy cursor có quét lại từ đầu hay không.
                captured["request-deep"] = captured["request-first"]
                for _ in range(max(1, args.requests // 100)):
                    cursor = response.json().get("nextCursor")
                    if not cursor:
                        break
                    params = {"limit": 50, "cursor": cursor}
                    response, sql = _captured_selects(
                        engine,
                        lambda params=params: client.get(
                            f"/api/v1/projects/{project_id}/requests", params=params
                        ),
                    )
                    _raise(response)
                    captured["request-deep"] = _pick(sql, "FROM request")
                response, sql = _captured_selects(
                    engine, lambda: client.get(f"/api/v1/projects/{project_id}/repositories")
                )
                _raise(response)
                repository_id = response.json()["items"][0]["repository_id"]
                response, sql = _captured_selects(
                    engine,
                    lambda: client.get(
                        f"/api/v1/projects/{project_id}/repositories/{repository_id}/operations"
                    ),
                )
                _raise(response)
                captured["operations"] = _pick(sql, "FROM repository_operation")
            plans = [
                (name, plan)
                for name, plan in (
                    ("request-first", _explain(engine, [captured["request-first"]])[0]),
                    ("request-deep", _explain(engine, [captured["request-deep"]])[0]),
                    ("event", _explain(engine, [captured["event"]])[0]),
                    ("operations", _explain(engine, [captured["operations"]])[0]),
                )
            ]
            bad = [
                name
                for name, plan in plans
                if re.search(r"Seq Scan on (request|event|repository_operation)\b", plan, re.I)
            ]
            backup_started = time.perf_counter()
            bundle = create_backup(Settings(database_url=url, data_dir=data_dir), backup_dir)
            backup_seconds = time.perf_counter() - backup_started
            verify_started = time.perf_counter()
            report = verify_backup(bundle)
            verify_seconds = time.perf_counter() - verify_started
            if not report.ok:
                raise RuntimeError("backup verification failed")
            admin = make_engine(
                make_url(url).set(database="postgres").render_as_string(hide_password=False)
            ).execution_options(isolation_level="AUTOCOMMIT")
            name = f"aegisflow_benchmark_{uuid.uuid4().hex}"
            extra_url = make_url(url).set(database=name).render_as_string(hide_password=False)
            with admin.begin() as connection:
                connection.execute(text(f'CREATE DATABASE "{name}"'))
            restore_started = time.perf_counter()
            restore(bundle, extra_url, Path(temporary) / "restored")
            restore_seconds = time.perf_counter() - restore_started
            with admin.begin() as connection:
                connection.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
            admin.dispose()
            extra_url = None
            measurements = {
                "snapshot": (*_percentiles(snapshot_values), len(snapshot_values)),
                "approval": (*_percentiles(approval_values), len(approval_values)),
                "event": (*_percentiles(event_values), len(event_values)),
                "backup": (backup_seconds, backup_seconds, backup_seconds, 1),
                "verify": (verify_seconds, verify_seconds, verify_seconds, 1),
                "restore": (restore_seconds, restore_seconds, restore_seconds, 1),
            }
            print(f"Postgres: {postgres}")
            cpu, cpu_count, ram = _hardware()
            print(
                f"CPU: {cpu}; count: {cpu_count}; RAM: {ram}; "
                f"Python: {platform.python_version()}; date: {datetime.now(UTC).date().isoformat()}"
            )
            print(f"Rows: {counts}")
            for name, (p50, p95, maximum, count) in measurements.items():
                target, unit = TARGETS.get(name, (None, "s"))
                result = "no target" if target is None else "pass" if p95 < target else "fail"
                print(
                    f"{name}: p50={p50:.3f} {unit}, p95={p95:.3f} {unit}, "
                    f"max={maximum:.3f} {unit}, samples={count}, "
                    f"target < {TARGET_TEXT.get(name, '-')}: {result}"
                )
            if args.markdown:
                _write_markdown(
                    ROOT / "docs/operations/k03-measurements.md",
                    {
                        "date": datetime.now(UTC).date().isoformat(),
                        "postgres": postgres,
                        "python": platform.python_version(),
                        "cpu": cpu,
                        "cpu_count": cpu_count,
                        "ram": ram,
                        "rows": counts,
                    },
                    measurements,
                    plans,
                )
            # Bản smoke nhỏ có thể bị planner chọn Seq Scan dù index đúng; gate này dành cho cỡ đo chuẩn.
            return 1 if bad and args.requests >= 1000 else 0
    finally:
        if server is not None:
            server.should_exit = True
            if "thread" in locals():
                thread.join(timeout=5)
        if extra_url:
            admin = make_engine(
                make_url(url).set(database="postgres").render_as_string(hide_password=False)
            ).execution_options(isolation_level="AUTOCOMMIT")
            with admin.begin() as connection:
                connection.execute(
                    text(f'DROP DATABASE IF EXISTS "{make_url(extra_url).database}" WITH (FORCE)')
                )
            admin.dispose()
        try:
            _reset(engine)
        finally:
            engine.dispose()


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


if __name__ == "__main__":
    raise SystemExit(main())
