import asyncio
import os
import socket
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import uvicorn
from sqlalchemy import func, select

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def live_server(settings, engine, db):
    from aegisflow.api.app import create_app
    from aegisflow.testing.server import wrap_app

    app = create_app(settings, engine, stream_poll_interval=0.12, stream_session_interval=30)
    wrapped = wrap_app(app, settings, engine)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(wrapped, log_level="error"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert server.started
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()
        assert not thread.is_alive()


def _reset(client: httpx.Client) -> dict[str, str]:
    response = client.post("/__test__/reset")
    assert response.status_code == 200
    return response.json()


def _login(client: httpx.Client, password: str, origin: str) -> dict[str, str]:
    response = client.post(
        "/api/v1/session",
        json={"password": password},
        headers={"Origin": origin, "Host": "console.yucrew.localhost"},
    )
    assert response.status_code == 200
    return {
        "Origin": origin,
        "X-CSRF-Token": response.json()["csrfToken"],
        "Cookie": f"__Host-aegisflow={response.cookies.get('__Host-aegisflow')}",
        "Host": "console.yucrew.localhost",
    }


def _client(base: str) -> httpx.Client:
    return httpx.Client(base_url=base, timeout=30)


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+psycopg://localhost/not_test",
        "postgresql+psycopg://192.0.2.1/aegisflow_test",
        "postgresql+psycopg://localhost/aegisflow_test?dbname=other",
    ],
)
def test_server_rejects_foreign_database(url):
    env = os.environ | {"YUCREW_TEST_DATABASE_URL": url}
    result = subprocess.run(
        [sys.executable, "-m", "aegisflow.testing.server", "--port", "18765"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 2
    assert result.stdout.strip() == b"invalid_test_database"


def test_production_modules_do_not_import_server():
    base = ROOT / "backend/aegisflow"
    for path in base.rglob("*.py"):
        if "testing" not in path.relative_to(base).parts:
            assert "aegisflow.testing.server" not in path.read_text()


def test_reset_exposes_two_projects_with_pending_plan_gates(live_server, settings, engine):
    with _client(live_server) as client:
        data = _reset(client)
        headers = _login(client, data["password"], settings.console_origin)
        response = client.get("/api/v1/portfolio", headers=headers)
        assert response.status_code == 200
        items = response.json()["waitingForOwner"]["items"]
        assert {"fixture-workspace", "fixture-reading"} <= {
            item["project"]["id"] for item in items if item["gateRunId"]
        }
        from aegisflow.db import tables

        # The seeded repository binding points at a real, pinned local clone.
        with engine.connect() as conn:
            binding = conn.execute(
                select(tables.repository_binding).where(
                    tables.repository_binding.c.project_id == "fixture-workspace"
                )
            ).one()
        clone = Path(binding.clone_path)
        assert (clone / "src" / "app.py").is_file()
        head = subprocess.check_output(
            ["git", "-C", str(clone), "rev-parse", "HEAD"], text=True, stderr=subprocess.DEVNULL
        ).strip()
        assert binding.remote_sha == head


def test_reset_twice_gives_the_same_state_and_a_working_login(live_server, settings, engine):
    from aegisflow.db import tables

    with _client(live_server) as client:
        states, counts = [], []
        for _ in range(2):
            data = _reset(client)
            headers = _login(client, data["password"], settings.console_origin)
            with engine.connect() as conn:
                states.append(
                    tuple(
                        tuple(
                            conn.execute(
                                select(
                                    *(
                                        col
                                        for col in table.c
                                        if not (table is tables.project and col.name == "created_at")
                                    )
                                ).order_by(*table.primary_key.columns)
                            ).all()
                        )
                        for table in (
                            tables.project,
                            tables.request,
                            tables.repository_binding,
                            tables.repository_profile,
                        )
                    )
                )
                counts.append(
                    tuple(
                        conn.scalar(select(func.count()).select_from(table))
                        for table in (
                            tables.project,
                            tables.request,
                            tables.repository_binding,
                            tables.repository_profile,
                        )
                    )
                )
            assert client.get("/api/v1/session", headers=headers).status_code == 200
        assert counts[0] == counts[1]
        assert states[0] == states[1]
        assert counts[0][0] > 0 and counts[0][1] > 0 and counts[0][2] == 2


def test_restored_fault_uses_the_system_restore_view(live_server, settings):
    with _client(live_server) as client:
        data = _reset(client)
        headers = _login(client, data["password"], settings.console_origin)
        response = client.post("/__test__/fault", json={"kind": "system_restored"})
        assert response.status_code == 200
        view = client.get("/api/v1/system", headers=headers)
        assert view.status_code == 200
        assert view.json()["paused"] is True
        assert view.json()["pauseReason"] == "restored"


def test_cli_report_fault_uses_runtime_conformance_shape(live_server, settings):
    with _client(live_server) as client:
        data = _reset(client)
        headers = _login(client, data["password"], settings.console_origin)
        response = client.post("/__test__/fault", json={"kind": "cli_report_ready"})
        assert response.status_code == 200
        runtime = client.get("/api/v1/runtime", headers=headers)
        assert runtime.status_code == 200
        codex = next(item for item in runtime.json()["profiles"] if item["id"] == "codex-linux")
        assert codex["report"]["status"] == "certified"
        assert codex["installedVersion"] == "0.171.0"
        assert len(codex["report"]["cases"]) == 14
        assert codex["report"]["exceptions"][0]["code"] == "codex-mcp-resources"


def test_repository_connected_fault_registers_a_ready_binding(live_server, settings):
    with _client(live_server) as client:
        data = _reset(client)
        headers = _login(client, data["password"], settings.console_origin)
        response = client.post(
            "/__test__/fault",
            json={
                "kind": "repository_connected",
                "projectId": "fixture-reading",
                "url": "https://github.com/example/fault-repository",
            },
        )
        assert response.status_code == 200
        items = client.get("/api/v1/projects/fixture-reading/repositories", headers=headers).json()["items"]
        binding = next(item for item in items if item["url"].endswith("fault-repository"))
        assert binding["status"] == "ready"
        assert binding["permissions"] == {"can_read": True, "can_push": True, "can_open_pr": True}


def test_drop_commits_exactly_once(live_server, settings, engine):
    from aegisflow.db import tables

    with _client(live_server) as client:
        data = _reset(client)
        headers = _login(client, data["password"], settings.console_origin)
        repo = client.get(
            f"/api/v1/projects/{data['projectId']}/repositories/repository-1", headers=headers
        ).json()
        headers |= {"Idempotency-Key": "drop-once", "If-Match": repo["etag"]}
        client.post("/__test__/fault", json={"kind": "drop"})
        payload = {"revision": 1}
        assert (
            client.post(
                f"/api/v1/projects/{data['projectId']}/repositories/repository-1/disable",
                json=payload,
                headers=headers,
            ).status_code
            == 502
        )
        with engine.connect() as conn:
            assert (
                conn.scalar(
                    select(tables.repository_binding.c.status).where(
                        tables.repository_binding.c.id == "repository-1"
                    )
                )
                == "disabled"
            )
        replay = client.post(
            f"/api/v1/projects/{data['projectId']}/repositories/repository-1/disable",
            json=payload,
            headers=headers,
        )
        assert replay.status_code == 200
        with engine.connect() as conn:
            assert (
                conn.scalar(
                    select(func.count())
                    .select_from(tables.repository_operation)
                    .where(tables.repository_operation.c.action == "disable")
                )
                == 1
            )


def test_pending_executes_once_and_only_at_the_second_look(live_server, settings, engine):
    from aegisflow.db import tables

    with _client(live_server) as client:
        data = _reset(client)
        headers = _login(client, data["password"], settings.console_origin)
        headers["Idempotency-Key"] = "pending-once"
        client.post("/__test__/fault", json={"kind": "pending"})
        repo = client.get(
            f"/api/v1/projects/{data['projectId']}/repositories/repository-1", headers=headers
        ).json()
        headers |= {"If-Match": repo["etag"]}
        payload = {"revision": 1}
        first = client.post(
            f"/api/v1/projects/{data['projectId']}/repositories/repository-1/disable",
            json=payload,
            headers=headers,
        )
        assert first.status_code == 202
        with engine.connect() as conn:
            assert (
                conn.scalar(
                    select(tables.repository_binding.c.status).where(
                        tables.repository_binding.c.id == "repository-1"
                    )
                )
                == "ready"
            )
        status_url = first.json()["status_url"]
        assert client.get(status_url, headers=headers).status_code == 202
        second = client.get(status_url, headers=headers)
        assert second.status_code == 200, second.text
        assert client.get(status_url, headers=headers).status_code == 200
        with engine.connect() as conn:
            assert (
                conn.scalar(
                    select(func.count())
                    .select_from(tables.repository_operation)
                    .where(tables.repository_operation.c.action == "disable")
                )
                == 1
            )


def test_gap_skips_one_sequence_number(live_server, settings, engine):
    from aegisflow.db import tables

    with _client(live_server) as client:
        data = _reset(client)
        with engine.connect() as conn:
            before = conn.scalar(
                select(tables.stream_counter.c.last_seq).where(
                    tables.stream_counter.c.project_id == data["projectId"]
                )
            )
        response = client.post("/__test__/fault", json={"kind": "gap", "projectId": data["projectId"]})
        assert response.status_code == 200
        with engine.connect() as conn:
            sequences = conn.scalars(
                select(tables.event.c.stream_seq)
                .where(tables.event.c.project_id == data["projectId"])
                .order_by(tables.event.c.stream_seq)
                .where(tables.event.c.stream_seq > before)
            ).all()
        assert sequences == [before + 2]


def test_notify_off_still_delivers_through_polling(live_server, settings):
    with _client(live_server) as client:
        data = _reset(client)
        headers = _login(client, data["password"], settings.console_origin)
        client.post("/__test__/fault", json={"kind": "notify_off"})
        with client.stream(
            "GET", f"/api/v1/projects/{data['projectId']}/events?after=0", headers=headers
        ) as stream:
            assert stream.status_code == 200
            event = next(line for line in stream.iter_lines() if line.startswith("event:"))
            assert event == "event: change"


def test_repository_sync_is_finished_when_the_response_arrives(live_server, settings, engine):
    from aegisflow.db import tables

    with _client(live_server) as client:
        data = _reset(client)
        headers = _login(client, data["password"], settings.console_origin)
        repo = client.get(
            f"/api/v1/projects/{data['projectId']}/repositories/repository-1", headers=headers
        ).json()
        command_headers = headers | {"Idempotency-Key": "sync-now", "If-Match": repo["etag"]}
        response = client.post(
            f"/api/v1/projects/{data['projectId']}/repositories/repository-1/sync",
            json={"revision": 1},
            headers=command_headers,
        )
        assert response.status_code == 202
        with engine.connect() as conn:
            assert (
                conn.scalar(
                    select(tables.repository_operation.c.status)
                    .where(
                        tables.repository_operation.c.project_id == data["projectId"],
                        tables.repository_operation.c.action == "sync",
                    )
                    .order_by(tables.repository_operation.c.started_at.desc())
                    .limit(1)
                )
                == "succeeded"
            )


def test_other_commands_do_not_drain(live_server, settings, engine):
    from aegisflow.db import tables

    with _client(live_server) as client:
        data = _reset(client)
        headers = _login(client, data["password"], settings.console_origin) | {
            "Idempotency-Key": "create-no-drain"
        }
        payload = {"title": "A request", "workflow": "feature", "touchesUi": False, "draft": False}
        assert (
            client.post(
                f"/api/v1/projects/{data['projectId']}/requests", json=payload, headers=headers
            ).status_code
            == 201
        )
        with engine.connect() as conn:
            assert (
                conn.scalar(
                    select(func.count())
                    .select_from(tables.outbox)
                    .where(tables.outbox.c.topic == "request.submitted", tables.outbox.c.done_at.is_(None))
                )
                == 1
            )


def test_sigterm_with_an_open_stream_exits_and_removes_the_data_directory(tmp_path):
    env = os.environ | {"TMPDIR": str(tmp_path)}
    port_sock = socket.socket()
    port_sock.bind(("127.0.0.1", 0))
    port = port_sock.getsockname()[1]
    port_sock.close()
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "aegisflow.testing.server",
            "--port",
            str(port),
            "--console-origin",
            "https://console.yucrew.localhost:8443",
        ],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert process.stdout is not None
    assert process.stdout.readline().strip() == "ready"
    try:
        with _client(f"http://127.0.0.1:{port}") as client:
            data = _reset(client)
            headers = _login(client, data["password"], "https://console.yucrew.localhost:8443")
            with client.stream(
                "GET", f"/api/v1/projects/{data['projectId']}/events?after=0", headers=headers
            ) as response:
                assert response.status_code == 200
                process.terminate()
                process.wait(timeout=5)
            assert process.returncode in (0, -15)
            assert list(tmp_path.iterdir()) == []
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)


def test_reset_restores_notifications_after_notify_off_was_sent_twice(settings, engine, db):
    from aegisflow.api.app import create_app
    from aegisflow.testing.server import wrap_app

    app = create_app(settings, engine)
    wrapper = wrap_app(app, settings, engine)
    wake = app.state.hub.wake
    transport = httpx.ASGITransport(app=wrapper)

    async def send_twice() -> None:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            for _ in range(2):
                await client.post("/__test__/fault", json={"kind": "notify_off"})

    asyncio.run(send_twice())
    assert app.state.hub.wake != wake
    wrapper.clear_faults()
    assert app.state.hub.wake == wake


def test_server_uses_supplied_data_directory(tmp_path):
    port_sock = socket.socket()
    port_sock.bind(("127.0.0.1", 0))
    port = port_sock.getsockname()[1]
    port_sock.close()
    process = subprocess.Popen(
        [sys.executable, "-m", "aegisflow.testing.server", "--port", str(port), "--data-dir", str(tmp_path)],
        cwd=ROOT,
        env=os.environ.copy(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert process.stdout is not None
        assert process.stdout.readline().strip() == "ready"
        with _client(f"http://127.0.0.1:{port}") as client:
            _reset(client)
        assert any(tmp_path.rglob("*"))
    finally:
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=10)


def test_worker_silent_ages_every_heartbeat(live_server, engine):
    from datetime import timedelta

    from sqlalchemy import insert

    from aegisflow.db import tables

    with engine.begin() as conn:
        now = conn.scalar(select(func.clock_timestamp()))
        conn.execute(
            insert(tables.worker_heartbeat),
            [
                {"worker_id": "silent-test-a", "started_at": now, "seen_at": now},
                {"worker_id": "silent-test-b", "started_at": now, "seen_at": now},
            ],
        )
    with _client(live_server) as client:
        response = client.post("/__test__/fault", json={"kind": "worker_silent"})
        assert response.status_code == 200
    with engine.connect() as conn:
        rows = conn.execute(select(tables.worker_heartbeat.c.seen_at, func.clock_timestamp())).all()
    assert len(rows) >= 2
    assert all(clock - seen >= timedelta(seconds=60) for seen, clock in rows)


def test_request_budget_fault_creates_and_updates_fund(live_server, engine):
    from aegisflow.db import tables as t

    with _client(live_server) as client:
        data = _reset(client)
        with engine.connect() as conn:
            request_id = conn.scalar(
                select(t.request.c.id).where(t.request.c.project_id == data["projectId"]).limit(1)
            )
        for limit in (500, 900):
            response = client.post(
                "/__test__/fault",
                json={"kind": "request_budget", "requestId": request_id, "tokenLimit": limit},
            )
            assert response.status_code == 200
            with engine.connect() as conn:
                rows = conn.execute(
                    select(t.budget_fund).where(
                        t.budget_fund.c.scope == "request",
                        t.budget_fund.c.project_id == data["projectId"],
                        t.budget_fund.c.scope_key == request_id,
                    )
                ).all()
                assert len(rows) == 1
                assert rows[0].limit_tokens == limit
        for body in (
            {"requestId": "missing", "tokenLimit": 5},
            {"requestId": request_id, "tokenLimit": 0},
            {"requestId": request_id, "tokenLimit": True},
        ):
            assert client.post("/__test__/fault", json={"kind": "request_budget", **body}).status_code == 422


def test_usage_unknown_fault_preserves_ledger_invariant(live_server, engine):
    from aegisflow.db import tables as t
    from aegisflow.usage.funds import CallScope, lock_funds
    from aegisflow.usage.policy import BudgetPolicy
    from aegisflow.usage.reserve import mark_unknown, reserve, resolve
    from tests.usage import assert_invariant

    with _client(live_server) as client:
        data = _reset(client)
        project = data["projectId"]
        with engine.begin() as conn:
            request_id = conn.scalar(select(t.request.c.id).where(t.request.c.project_id == project).limit(1))
            funds = lock_funds(
                conn, CallScope(project_id=project, request_id=request_id), defaults=BudgetPolicy()
            )
            reserve(conn, "settled-test-call", funds, 100, project_id=project, request_id=request_id)
            mark_unknown(conn, project, "settled-test-call")
            actor = conn.scalar(select(t.actor.c.id).where(t.actor.c.kind == "owner").limit(1))
            resolve(conn, project, "settled-test-call", 10, actor_id=actor)
        response = client.post("/__test__/fault", json={"kind": "usage_unknown", "requestId": request_id})
        assert response.status_code == 200
        with engine.connect() as conn:
            rows = conn.execute(
                select(t.reservation).where(
                    t.reservation.c.project_id == project, t.reservation.c.request_id == request_id
                )
            ).all()
            assert any(row.id == "settled-test-call" and row.status == "settled" for row in rows)
            pending = [row for row in rows if row.status == "pending"]
            assert len(pending) == 1 and pending[0].pending_since is not None
            assert_invariant(conn)
        assert (
            client.post("/__test__/fault", json={"kind": "usage_unknown", "requestId": "missing"}).status_code
            == 422
        )


def test_lessons_learnt_leaves_what_learn_leaves(live_server, settings, engine):
    from aegisflow.db import tables as t

    with _client(live_server) as client:
        data = _reset(client)
        project = data["projectId"]
        response = client.post("/__test__/fault", json={"kind": "lessons_learnt", "projectId": project})
        assert response.status_code == 200
        request_id = response.json()["requestId"]
        for body in ({}, {"projectId": "missing"}, {"projectId": 3}):
            refused = client.post("/__test__/fault", json={"kind": "lessons_learnt"} | body)
            assert refused.status_code == 422
        headers = _login(client, data["password"], settings.console_origin)
        path = f"/api/v1/projects/{project}/knowledge/proposals"
        proposals = client.get(path, headers=headers).json()["items"]
    assert [item["target"] for item in proposals] == ["AGENTS.md"]
    version, source = t.knowledge_version, t.knowledge_source
    with engine.connect() as conn:
        rows = conn.execute(
            select(version.c.status, version.c.hold_reason, source.c.stacks)
            .join(source, source.c.id == version.c.source_id)
            .where(source.c.project_id == project)
            .order_by(version.c.status)
        ).all()
        learnt = conn.execute(
            select(t.event.c.payload).where(
                t.event.c.project_id == project, t.event.c.type == "knowledge.lessons_proposed"
            )
        ).scalar_one()
        origins = conn.scalars(
            select(t.knowledge_origin.c.request_id).where(t.knowledge_origin.c.project_id == project)
        ).all()
        status = conn.execute(
            select(t.request.c.status, t.stage_run.c.status)
            .join(t.stage_run, t.stage_run.c.request_id == t.request.c.id)
            .where(t.request.c.id == request_id)
        ).one()
    assert [tuple(row) for row in rows] == [
        ("draft", None, ["python"]),
        ("pending", "rule_conflict: tests.required AGENTS.md:2", ["python"]),
    ]
    assert (learnt["proposed"], learnt["held"], learnt["requestId"]) == (2, 1, request_id)
    assert origins == [request_id] * 2
    assert tuple(status) == ("merged", "succeeded")


def test_quota_fault_waits_and_try_now_wakes(live_server, settings, engine):
    from aegisflow.db import tables as t

    with _client(live_server) as client:
        data = _reset(client)
        headers = _login(client, data["password"], settings.console_origin)
        project = data["projectId"]
        created = client.post(
            f"/api/v1/projects/{project}/requests",
            json={"title": "Quota test", "workflow": "feature", "touchesUi": False, "draft": False},
            headers=headers | {"Idempotency-Key": "quota-create"},
        )
        assert created.status_code == 201
        with engine.connect() as conn:
            request_id = conn.scalar(select(t.request.c.id).where(t.request.c.title == "Quota test"))
        assert (
            client.post("/__test__/fault", json={"kind": "quota_wait", "requestId": "missing"}).status_code
            == 422
        )
        response = client.post("/__test__/fault", json={"kind": "quota_wait", "requestId": request_id})
        with engine.connect() as conn:
            states = conn.execute(
                select(t.stage_run.c.status, t.stage_run.c.reason, t.stage_run.c.not_before).where(
                    t.stage_run.c.request_id == request_id
                )
            ).all()
        assert response.status_code == 200, states
        path = f"/api/v1/projects/{project}/requests/{request_id}"
        view = client.get(path, headers=headers)
        assert view.status_code == 200
        assert view.json()["request"]["quotaWait"]["nextTryAt"] is not None
        wake = client.post(path + "/try-now", json={}, headers=headers | {"Idempotency-Key": "quota-wake"})
        assert wake.status_code == 200
        assert client.get(path, headers=headers).json()["request"]["quotaWait"] is None


def test_reset_clears_accounts_and_account_files(live_server, settings, engine):
    from sqlalchemy import insert

    from aegisflow.db import tables as t
    from aegisflow.runtime.sealed_box import WorkerBox

    with _client(live_server) as client:
        _reset(client)
        box = WorkerBox(engine, settings.data_dir)
        account_dir = settings.data_dir / "runtime" / "accounts" / "test-account"
        account_dir.mkdir(parents=True)
        (account_dir / "token").write_bytes(b"fixture")
        for name in ("signin", "signin-store"):
            folder = settings.data_dir / "runtime" / name
            folder.mkdir(parents=True)
            (folder / "fixture").write_bytes(b"fixture")
        with engine.begin() as conn:
            conn.execute(
                insert(t.runtime_account).values(
                    id="test-account", provider="anthropic", label="Test", status="active"
                )
            )
            conn.execute(
                insert(t.runtime_account_model).values(
                    allowed=True,
                    account_id="test-account",
                    model="fake",
                    status="available",
                    source="fake",
                    checked_at=func.now(),
                )
            )
        data = _reset(client)
        headers = _login(client, data["password"], settings.console_origin)
        response = client.get("/api/v1/accounts", headers=headers)
        assert response.status_code == 200
        assert all(not cli["accounts"] for cli in response.json()["clis"])
        assert not account_dir.exists()
        assert all(not (settings.data_dir / "runtime" / name).exists() for name in ("signin", "signin-store"))
        with engine.connect() as conn:
            # Dữ liệu mẫu chỉ giữ tài khoản đã xóa, để lượt chạy cũ còn tên.
            assert set(conn.scalars(select(t.runtime_account.c.status))) == {"revoked"}
            assert (
                conn.scalar(select(t.runtime_account.c.id).where(t.runtime_account.c.id == "test-account"))
                is None
            )
            assert conn.scalar(select(func.count()).select_from(t.runtime_account_model)) == 0
            assert conn.scalar(select(t.runtime_box_key.c.key_id)) == box.key_id


def test_accounts_on_enables_both_clis_and_reset_restores_simulation(live_server, settings, engine):
    from aegisflow.db import tables as t

    with _client(live_server) as client:
        data = _reset(client)
        headers = _login(client, data["password"], settings.console_origin)
        before = client.get("/api/v1/runtime", headers=headers)
        assert before.status_code == 200
        assert before.json()["roles"] == []

        response = client.post("/__test__/fault", json={"kind": "accounts_on"})
        assert response.status_code == 200
        runtime = client.get("/api/v1/runtime", headers=headers)
        assert runtime.status_code == 200
        assert len(runtime.json()["roles"]) == 6
        with engine.connect() as conn:
            assert set(
                conn.scalars(
                    select(t.runtime_profile.c.id).where(
                        t.runtime_profile.c.id.in_(("claude-linux", "codex-linux"))
                    )
                )
            ) == {"claude-linux", "codex-linux"}
            assert set(
                conn.scalars(
                    select(t.runtime_profile.c.status).where(
                        t.runtime_profile.c.id.in_(("claude-linux", "codex-linux"))
                    )
                )
            ) == {"enabled"}

        reset = _reset(client)
        headers = _login(client, reset["password"], settings.console_origin)
        restored = client.get("/api/v1/runtime", headers=headers)
        assert restored.status_code == 200
        assert restored.json()["roles"] == []
        assert settings.execution == "simulated"


def test_reset_restores_installed_agent_snapshot(live_server, engine):
    from aegisflow.db import tables as t

    with _client(live_server) as client:
        _reset(client)
        with engine.connect() as conn:
            first = conn.execute(select(t.agent_snapshot)).all()
        _reset(client)
        with engine.connect() as conn:
            second = conn.execute(select(t.agent_snapshot)).all()
    assert len(first) == len(second) == 1
    assert first[0].version == second[0].version
    assert first[0].origin == second[0].origin == "installed"


def test_release_ready_until_reset(live_server, settings):
    with _client(live_server) as client:
        data = _reset(client)
        headers = _login(client, data["password"], settings.console_origin)
        assert client.get("/api/v1/evaluations/release", headers=headers).json()["allowed"] is False
        assert client.post("/__test__/fault", json={"kind": "release_ready"}).status_code == 200
        assert client.get("/api/v1/evaluations/release", headers=headers).json()["allowed"] is True
        data = _reset(client)
        headers = _login(client, data["password"], settings.console_origin)
        assert client.get("/api/v1/evaluations/release", headers=headers).json()["allowed"] is False


def test_system_report_fault(settings, engine, db):
    from fastapi.testclient import TestClient

    from aegisflow.api.app import create_app
    from aegisflow.db import tables
    from aegisflow.testing.server import wrap_app

    with TestClient(wrap_app(create_app(settings, engine), settings, engine)) as client:
        assert client.post("/__test__/fault", json={"kind": "system_report"}).status_code == 200
        with engine.connect() as conn:
            row = conn.execute(select(tables.system_status)).mappings().one()
            assert row["report"]["install"]["kind"] == "compose"
            command = conn.execute(select(tables.system_command)).mappings().one()
            assert (command["service"], command["state"]) == ("preview", "waiting")
            assert {s["id"]: s["state"] for s in row["report"]["services"]} == {
                "worker": "running",
                "preview": "stopped",
            }
        assert client.post("/__test__/fault", json={"kind": "system_stale"}).status_code == 200
        with engine.connect() as conn:
            row = conn.execute(select(tables.system_status.c.checked_at, func.clock_timestamp())).one()
            assert (row[1] - row[0]).total_seconds() > 60
        from aegisflow.ops import store

        with engine.begin() as conn:
            store.write_backup_status(conn, {"backups": [{"name": "timer-backup"}]}, datetime.now(UTC))
        assert client.post("/__test__/fault", json={"kind": "system_managed"}).status_code == 200
        with engine.connect() as conn:
            row = conn.execute(select(tables.system_status)).mappings().one()
            assert row["report"]["install"] == {"kind": "compose", "canManage": True}
            assert row["report"]["backup"] == {"backups": [{"name": "timer-backup"}]}
            assert (datetime.now(UTC) - row["checked_at"]).total_seconds() < 5
