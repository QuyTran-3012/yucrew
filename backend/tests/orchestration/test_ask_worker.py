import json
import os
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

import pytest
from sqlalchemy import insert, select, update

from aegisflow.ask_manager import history
from aegisflow.db import tables as t
from aegisflow.runtime.accounts import add_local_account
from tests.orchestration.conftest import REGISTRY
from tests.runtime.test_provider_egress import certificate_files

STAGE = REGISTRY.workflows["small-change"].planning[0]


@pytest.fixture
def scenario(
    client, signed_in, member_project, bind_repository, engine, database_url, owner, tmp_path, monkeypatch
):
    original_connect = socket.socket.connect

    def guarded(sock, address):
        if isinstance(address, tuple) and address[0] != "127.0.0.1":
            raise AssertionError("external connection")
        return original_connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", guarded)
    processes = []
    received = []
    release = threading.Event()
    mode = ["hang"]
    ca, private = certificate_files(tmp_path)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            received.append(1)
            current = mode[0]
            if current == "hang":
                release.wait(90)
                return
            if current == "broken":
                self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n{")
                self.wfile.flush()
                self.connection.shutdown(socket.SHUT_RDWR)
                return
            value = {
                "id": uuid4().hex,
                "model": "cheap",
                "output": [
                    {
                        "type": "message",
                        "content": [
                            {
                                "type": "output_text",
                                "text": json.dumps(
                                    {"blocks": [{"kind": "finding", "text": "Ready", "refs": []}]}
                                ),
                            }
                        ],
                    }
                ],
                "usage": {"input_tokens": 4, "output_tokens": 2},
            }
            raw = json.dumps(value).encode()
            self.wfile.write(
                b"HTTP/1.1 200 OK\r\nContent-Length: " + str(len(raw)).encode() + b"\r\n\r\n" + raw
            )

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(ca, private)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    account = add_local_account(engine, tmp_path, "openai", "Fake", "fake-" + uuid4().hex)
    with engine.begin() as conn:
        conn.execute(
            update(t.runtime_account)
            .where(t.runtime_account.c.id == account)
            .values(custom_origin=f"https://provider.test:{server.server_port}", api_path="/v1")
        )
        conn.execute(
            insert(t.runtime_account_model).values(
                allowed=True,
                account_id=account,
                model="cheap",
                status="available",
                source="fake",
                checked_at=datetime.now(UTC),
            )
        )

    def submit(number):
        project = member_project(f"process-{number}")
        bind_repository(project)
        response = client.post(
            f"/api/v1/projects/{project}/requests",
            json={
                "title": f"Process {number}",
                "workflow": "small-change",
                "touchesUi": False,
                "draft": False,
            },
            headers=signed_in | {"Idempotency-Key": f"process-{number}"},
        )
        assert response.status_code == 201
        return project

    def question(project):
        with engine.begin() as conn:
            return history.start(
                conn,
                owner,
                uuid4().hex,
                project,
                "manager",
                history.NewQuestion(text="Status?", kind="chat", language="en"),
            ).question_id

    def start(slow=False):
        env = os.environ | {
            "YUCREW_DATABASE_URL": database_url,
            "YUCREW_DATA_DIR": str(tmp_path),
            "PROCESS_DIR": str(tmp_path),
            "CA_FILE": str(ca),
            "SLOW_STAGE": STAGE if slow else "",
        }
        proc = subprocess.Popen([sys.executable, "-m", "tests.orchestration.ask_worker"], env=env)
        processes.append(proc)
        return proc

    def wait(predicate, timeout=25):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            threading.Event().wait(0.05)
        raise AssertionError("condition timed out")

    def row(table, key):
        with engine.connect() as conn:
            return conn.execute(select(table).where(table.c.id == key)).one()

    def gate(project):
        with engine.connect() as conn:
            return (
                conn.scalar(select(t.request.c.status).where(t.request.c.project_id == project))
                == "waiting_approval"
            )

    yield submit, question, start, wait, row, gate, received, mode, tmp_path
    release.set()
    for proc in processes:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=10)
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def test_hanging_provider_does_not_block_planning(scenario):
    submit, question, start, wait, row, gate, received, _, _ = scenario
    project = submit("hang")
    q = question(project)
    start()
    wait(lambda: len(received) == 1)
    wait(lambda: gate(project))
    assert row(t.ask_question, q).state == "running"


def test_sigterm_during_hanging_provider(scenario, engine):
    submit, question, start, wait, row, gate, received, mode, _ = scenario
    project = submit("term")
    q = question(project)
    proc = start()
    wait(lambda: len(received) == 1)
    assert row(t.ask_question, q).state == "running"
    proc.send_signal(signal.SIGTERM)
    assert proc.wait(timeout=10) == 0
    # Worker sau kết thúc câu và không gửi lại.
    with engine.begin() as conn:
        conn.execute(
            update(t.ask_question)
            .where(t.ask_question.c.id == q)
            .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    mode[0] = "answer"
    start()
    wait(lambda: row(t.ask_question, q).state == "failed")
    assert len(received) == 1


def test_killed_call_is_not_sent_again(scenario, engine):
    submit, question, start, wait, row, gate, received, mode, _ = scenario
    project = submit("kill")
    q = question(project)
    proc = start()
    wait(lambda: len(received) == 1)
    proc.kill()
    proc.wait(timeout=10)
    with engine.begin() as conn:
        conn.execute(
            update(t.ask_question)
            .where(t.ask_question.c.id == q)
            .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
    mode[0] = "answer"
    start()
    wait(lambda: row(t.ask_question, q).state == "failed")
    assert row(t.ask_question, q).reason in ("worker_lost", "provider_unclear")
    with engine.connect() as conn:
        calls = conn.execute(select(t.ask_call).where(t.ask_call.c.question_id == q)).all()
    assert len(calls) == 1
    assert calls[0].status == "pending"
    assert calls[0].send_state == "unknown"
    assert calls[0].reserved_tokens > calls[0].spent_tokens
    assert len(received) == 1


def test_question_runs_while_all_stage_slots_are_busy(scenario):
    submit, question, start, wait, row, gate, received, mode, path = scenario
    projects = [submit(f"busy-{i}") for i in range(3)]
    mode[0] = "answer"
    start(slow=True)
    wait(lambda: len(list(path.glob("stage-*"))) == 3)
    q = question(projects[0])
    wait(lambda: row(t.ask_question, q).state in ("done", "failed"))
    assert row(t.ask_question, q).state == "done"
    assert not (path / "go").exists()
    (path / "go").touch()
    wait(lambda: all(gate(p) for p in projects))


def test_partial_response_fails_then_next_question_succeeds(scenario):
    submit, question, start, wait, row, gate, received, mode, _ = scenario
    project = submit("broken")
    mode[0] = "broken"
    first = question(project)
    proc = start()
    wait(lambda: row(t.ask_question, first).state == "failed")
    assert row(t.ask_question, first).reason
    mode[0] = "answer"
    second = question(project)
    wait(lambda: row(t.ask_question, second).state in ("done", "failed"))
    assert row(t.ask_question, second).state == "done"
    assert proc.poll() is None
    assert len(received) == 2
