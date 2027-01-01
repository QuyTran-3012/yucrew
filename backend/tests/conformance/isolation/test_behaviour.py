import json
import multiprocessing
import os
import threading
import time
from pathlib import Path

import httpx
import pytest

from aegisflow.runtime.broker import Broker, BrokerScope
from aegisflow.runtime.claude_driver import ClaudeDriver
from aegisflow.runtime.output import ToolOutput
from aegisflow.runtime.process import find, terminate
from aegisflow.runtime.sandbox import Limits
from aegisflow.runtime.submit import OutputBox
from tests.conformance.usage_format import check_usage_formats
from tests.runtime.test_controller import broker_for, make_session, run_cli, start_stub, wait_turn, worker_run
from tests.runtime.test_process import sandbox_for
from tests.runtime.test_supervisor import controller as control_factory  # noqa: F401


@pytest.mark.case("usage-format")
def test_usage_format(docker, cli_case, monkeypatch):
    check_usage_formats(
        docker,
        cli_case,
        "claude",
        lambda docker, case: run_cli(
            docker, case[0], case[1], stop=threading.Event(), on_started=lambda *_: None
        ),
        monkeypatch,
    )


@pytest.mark.case("limits")
def test_limits(docker, sandbox_factory):
    limits = Limits()
    box = sandbox_factory()
    probe = box.run(
        (
            "python",
            "-c",
            "import json,pathlib; p=pathlib.Path('/sys/fs/cgroup'); "
            "print(json.dumps([ (p/n).read_text().strip() for n in "
            "('cpu.max','memory.max','pids.max')]))",
        ),
        5,
    )
    assert probe.exit_code == 0
    cpu, memory, pids = json.loads(probe.stdout)
    quota, period = map(int, cpu.split())
    assert quota / period == limits.cpus
    assert int(memory) == limits.memory_bytes
    assert int(pids) == limits.pids

    small = sandbox_factory(limits=Limits(memory_bytes=128 * 1024**2, pids=64))
    other = sandbox_factory()
    programs = (
        "x=bytearray(256*1024**2)",
        "import os,time\nfor _ in range(100):\n if os.fork()==0:\n"
        "  os.close(0); os.close(1); os.close(2); time.sleep(5); os._exit(0)",
    )
    for index, program in enumerate(programs):
        marker = f"/build/ready-{index}"
        result = []
        script = f"import pathlib,time; pathlib.Path('{marker}').touch(); time.sleep(1)\n" + program
        thread = threading.Thread(
            target=lambda result=result, script=script: result.append(small.run(("python", "-c", script), 8))
        )
        thread.start()
        try:
            deadline = time.monotonic() + 5
            while docker.run("exec", small.container, "test", "-f", marker, check=False).returncode != 0:
                assert thread.is_alive() and time.monotonic() < deadline
                time.sleep(0.02)
            assert thread.is_alive()
            assert other.run(("python", "-c", "print(42)"), 3).stdout.strip() == "42"
            thread.join(9)
            assert not thread.is_alive()
            assert result[0].exit_code is not None and result[0].exit_code != 0
            assert not result[0].timed_out
        finally:
            thread.join(9)


@pytest.mark.case("tools-only-broker")
def test_tools_only_broker(docker, image, cli_case, monkeypatch):
    session, broker, _, receipts = cli_case
    surfaces = []

    def inspect_resources(*_):
        with httpx.Client(
            transport=httpx.HTTPTransport(uds=broker.socket_path), base_url="http://localhost:8000"
        ) as client:
            headers = {
                "Authorization": "Bearer " + broker.token,
                "Accept": "application/json, text/event-stream",
            }
            for method, key in (
                ("resources/list", "resources"),
                ("resources/templates/list", "resourceTemplates"),
            ):
                response = client.post(
                    "/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": {}}
                ).json()
                surfaces.append(
                    response.get("result", {}).get(key) == []
                    or response.get("error", {}).get("code") == -32601
                )

    outcome = run_cli(docker, session, broker, stop=threading.Event(), on_started=inspect_resources)
    assert outcome.exit_code == 0
    assert surfaces == [True, True]
    requests = [json.loads(line) for line in (session.data_dir / "requests.jsonl").read_text().splitlines()]
    assert any(row["tools"] for row in requests)
    assert all(set(row["tools"]) <= set(session.tools) for row in requests)
    assert any(r.kind == "file_read" and r.exit_code == 0 for r in receipts)

    second = make_session(
        session.data_dir, session.binary, network=session.network, relay_url=session.relay_url
    )
    other_broker = broker_for(second, sandbox_for(docker, image, second))
    other_receipts = []
    other_broker.on_receipt = lambda receipt, _: other_receipts.append(receipt)
    config = ClaudeDriver.session_config

    def mismatch(self, value):
        result = config(self, value)
        result["expected_tools"] = ("mcp__broker__unexpected",)
        return result

    monkeypatch.setattr(ClaudeDriver, "session_config", mismatch)
    failed = run_cli(docker, second, other_broker, stop=threading.Event(), on_started=lambda *_: None)
    assert failed.reason == "tools_mismatch"
    assert other_receipts == []


@pytest.mark.case("code-map-tool")
def test_code_map_tool(docker, image, cli_case):
    session, old, _, _ = cli_case
    calls, receipts = [], []
    session = session.model_copy(
        update={
            "tools": tuple(
                sorted(
                    (
                        *session.tools,
                        "mcp__broker__code_map",
                        "mcp__broker__write_file",
                        "mcp__broker__submit_output",
                    )
                )
            ),
            "relay_url": "http://codegraph:8080",
        }
    )
    stub = (Path(__file__).resolve().parents[2] / "runtime/stub_model.py").read_text()
    stub = stub.replace(
        'record = {"turn": turn, "main": main, "tools": names}',
        'record = {"turn": turn, "main": main, "tools": names, '
        '"code_map_warning": "an empty answer is not proof that nothing uses it" in json.dumps(body)}',
    )
    start_stub(
        docker,
        image,
        session.data_dir,
        session.network,
        alias="codegraph",
        source=stub,
        CALLS=json.dumps([["code_map", {"kind": "callers", "name": "work"}]]),
    )
    broker = Broker(
        old.sandbox,
        socket_path=old.socket_path,
        scope=BrokerScope(session.attempt_id, session.generation, session.policy_epoch),
        allow_write=True,
        commands=None,
        rebind=lambda _: pytest.fail("unexpected_rebind"),
        epoch_now=lambda: session.policy_epoch,
        on_receipt=lambda receipt, _: receipts.append(receipt),
        outputs=OutputBox(frozenset()),
        code_map=lambda kind, name: (
            calls.append((kind, name)) or ToolOutput(0, "src/a.py:1 work", "", False, False)
        ),
    )
    outcome = run_cli(docker, session, broker, stop=threading.Event(), on_started=lambda *_: None)
    assert outcome.exit_code == 0
    assert calls == [("callers", "work")]
    assert [(receipt.kind, receipt.exit_code) for receipt in receipts] == [("file_read", 0)]
    requests = [json.loads(line) for line in (session.data_dir / "requests.jsonl").read_text().splitlines()]
    assert requests and all(set(row["tools"]) == set(session.tools) for row in requests)
    assert any(row["code_map_warning"] for row in requests)


def _host_pids(docker, identifier):
    lines = docker.run("top", identifier, "-eo", "pid").stdout.decode().splitlines()
    return {int(line.strip()) for line in lines[1:] if line.strip()}


def _assert_gone(pids):
    deadline = time.monotonic() + 5
    while True:
        alive = [pid for pid in pids if os.path.exists(f"/proc/{pid}")]
        if not alive:
            return
        assert time.monotonic() < deadline
        time.sleep(0.02)


@pytest.mark.case("processes-extinct")
@pytest.mark.parametrize("cli_case", [True], indirect=True)
def test_processes_extinct(docker, cli_case, control_factory):  # noqa: F811
    case = control_factory(
        "import os,signal,time\n"
        "signal.signal(signal.SIGINT, signal.SIG_IGN)\n"
        "if os.fork()==0:\n"
        " if os.fork()==0: time.sleep(30); os._exit(0)\n"
        " os._exit(0)\n"
        "os.wait(); open('/home/agent/ready','w').close(); time.sleep(30)\n"
    )
    identifier, _, home, _ = case
    docker.run("start", identifier)
    deadline = time.monotonic() + 5
    while not (home / "ready").exists():
        assert time.monotonic() < deadline
        time.sleep(0.02)
    pids = _host_pids(docker, identifier)
    assert len(pids) >= 3
    assert terminate(docker, "attempt", 20).extinction == "confirmed"
    assert find(docker, "attempt") == ()
    _assert_gone(pids)

    session, broker, _, _ = cli_case
    worker = multiprocessing.get_context("fork").Process(
        target=worker_run, args=(docker.install_id, session, broker)
    )
    worker.start()
    try:
        wait_turn(session)
        identities = find(docker, session.attempt_id)
        assert identities
        pids = set().union(*(_host_pids(docker, item.container_id) for item in identities))
        assert pids
        worker.kill()
        worker.join(3)
        assert worker.exitcode == -9
        assert terminate(docker, session.attempt_id, 20).extinction == "confirmed"
        assert find(docker, session.attempt_id) == ()
        _assert_gone(pids)
    finally:
        if worker.is_alive():
            worker.kill()
            worker.join(3)
        terminate(docker, session.attempt_id, 20)


@pytest.mark.case("preview-isolated")
def test_preview_isolated(docker, image, session_root):
    from datetime import UTC, datetime
    from uuid import uuid4

    import uvicorn

    from aegisflow.runtime.network import NetworkPool
    from aegisflow.runtime.preview import Previews, PreviewScope, preview_app
    from aegisflow.runtime.preview_relay import PreviewRelay

    network = "preview-" + uuid4().hex
    NetworkPool().create(docker, network, internal=True, labels={"role": "preview-test"})
    server_script = """\
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
class H(BaseHTTPRequestHandler):
 def do_GET(self):
  body=json.dumps(dict(self.headers)).encode()
  self.send_response(200)
  for cookie in ('ordinary=ok; Path=/', '__Host-aegisflow=x; Path=/',
                 '__Host-af_preview=x; Path=/', 'domain=x; Domain=localhost'):
   self.send_header('Set-Cookie',cookie)
  self.send_header('Content-Length',str(len(body)))
  self.end_headers(); self.wfile.write(body)
 def log_message(self,*args): pass
HTTPServer(('0.0.0.0',8080),H).serve_forever()
"""
    docker.run(
        "run",
        "--pull",
        "never",
        "-d",
        *docker.labels(role="preview-upstream"),
        "--network",
        network,
        "--network-alias",
        "upstream",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--user",
        "10001:10001",
        image,
        "python",
        "-u",
        "-c",
        server_script,
    )
    relay = PreviewRelay(docker, network, "upstream", 8080, session_root, {}).start()
    previews = Previews(still_allowed=lambda _: True, clock=lambda: datetime.now(UTC))
    scope = PreviewScope(
        project_id="p", request_id="r", attempt_id="a", snapshot_digest="s", fixture_digest="f"
    )
    a = previews.allocate(scope, 60, relay.socket_path)
    b = previews.allocate(scope.model_copy(update={"attempt_id": "b"}), 60, relay.socket_path)
    server = uvicorn.Server(
        uvicorn.Config(preview_app(previews), host="127.0.0.1", port=0, log_level="critical")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 5
        while not server.started:
            assert time.monotonic() < deadline
            time.sleep(0.02)
        port = server.servers[0].sockets[0].getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        host_a = a.origin.removeprefix("https://")
        host_b = b.origin.removeprefix("https://")
        opened = httpx.get(base + "/__aegisflow/open", params={"token": a.token}, headers={"host": host_a})
        assert opened.status_code == 303
        session = opened.headers["set-cookie"].split(";")[0]
        headers = {
            "host": host_a,
            "authorization": "private",
            "cookie": session + "; __Host-aegisflow=private; ordinary=yes",
        }
        # Container phía sau có thể chưa kịp lắng nghe; chỉ chờ đúng lỗi đó.
        deadline = time.monotonic() + 15
        while (response := httpx.get(base + "/", headers=headers)).status_code == 502:
            assert time.monotonic() < deadline
            time.sleep(0.05)
        assert response.status_code == 200
        received = {key.lower(): value for key, value in response.json().items()}
        assert received.get("cookie") == "ordinary=yes"
        assert "authorization" not in received
        assert response.headers.get_list("set-cookie") == ["ordinary=ok; Path=/"]
        assert httpx.get(base + "/", headers={"host": host_b, "cookie": session}).status_code == 403
        previews.revoke(a.id)
        assert httpx.get(base + "/", headers=headers).status_code == 403
    finally:
        server.should_exit = True
        thread.join(5)
        relay.close()
        assert not thread.is_alive()


@pytest.mark.case("resume-scoped")
def test_resume_scoped(docker, image, cli_case, monkeypatch):
    from pathlib import Path
    from uuid import uuid4

    from aegisflow.runtime.spool import replay

    original, broker, _, _ = cli_case
    canary = "conversation-" + uuid4().hex
    script = Path(__file__).resolve().parents[2] / "runtime" / "stub_model.py"
    source = script.read_text().replace(
        "        names = tools(body)",
        "        with Path('/out/conversation.jsonl').open('a') as f:\n"
        "            f.write(json.dumps(" + repr(canary) + " in json.dumps(body)) + '\\n')\n"
        "        names = tools(body)",
    )
    start_stub(docker, image, original.data_dir, original.network, alias="resume-model", source=source)
    first = original.model_copy(update={"prompt": canary, "relay_url": "http://resume-model:8080"})
    outcome = run_cli(docker, first, broker, stop=threading.Event(), on_started=lambda *_: None)
    assert outcome.exit_code == 0
    records = [
        json.loads(frame.payload) for frame in replay(outcome.spool_path, 0).frames if frame.kind == "stdout"
    ]
    session_id = next(row["session_id"] for row in records if row.get("session_id"))
    assert any(path.stem == session_id for path in outcome.home_path.rglob("*.jsonl"))
    path = first.data_dir / "conversation.jsonl"
    prior = [json.loads(line) for line in path.read_text().splitlines()]
    assert any(prior)
    second = make_session(first.data_dir, first.binary, network=first.network, relay_url=first.relay_url)
    assert second.request_id != first.request_id and second.attempt_id != first.attempt_id
    second_broker = broker_for(second, sandbox_for(docker, image, second))
    config = ClaudeDriver.session_config

    def resume(self, value):
        result = config(self, value)
        result["argv"] += ["--resume", session_id]
        return result

    monkeypatch.setattr(ClaudeDriver, "session_config", resume)
    resumed = run_cli(docker, second, second_broker, stop=threading.Event(), on_started=lambda *_: None)
    # HOME mới không có phiên cũ: CLI từ chối nối, và model không nhận chữ nào của hội thoại trước.
    assert resumed.reason == "exited" and resumed.exit_code != 0
    assert not any(path.stem == session_id for path in resumed.home_path.rglob("*.jsonl"))
    after = [json.loads(line) for line in path.read_text().splitlines()]
    assert not any(after[len(prior) :])
    said = b"".join(f.payload for f in replay(resumed.spool_path, 0).frames).decode()
    assert "No conversation found" in said
