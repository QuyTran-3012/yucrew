"""Các ca cần chạy Codex thật với model giả."""

import json
import multiprocessing
import threading
import time
from uuid import uuid4

import httpx
import pytest

from aegisflow.runtime import codex_driver
from aegisflow.runtime.broker import Broker, BrokerScope
from aegisflow.runtime.output import ToolOutput
from aegisflow.runtime.process import find, terminate
from aegisflow.runtime.spool import replay
from tests.conformance.isolation.test_behaviour import _assert_gone, _host_pids
from tests.conformance.isolation.test_containment import _hash
from tests.conformance.usage_format import check_usage_formats
from tests.runtime.test_codex_run import execute, start_stub
from tests.runtime.test_controller import broker_for, make_session, run_cli
from tests.runtime.test_process import sandbox_for


@pytest.mark.case("usage-format")
def test_usage_format(docker, image, codex_case, monkeypatch):
    check_usage_formats(
        docker,
        codex_case,
        "codex",
        lambda docker, case: execute(docker, image, case, [{"text": "done"}]),
        monkeypatch,
    )


@pytest.mark.case("code-map-tool")
def test_code_map_tool(docker, image, codex_case):
    session, old, network = codex_case
    calls, receipts = [], []
    session = session.model_copy(
        update={"tools": tuple(sorted((*session.tools, "mcp__broker__code_map", "mcp__broker__write_file")))}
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
        outputs=old.outputs,
        code_map=lambda kind, name: (
            calls.append((kind, name)) or ToolOutput(0, "src/a.py:1 work", "", False, False)
        ),
    )
    outcome = execute(
        docker,
        image,
        (session, broker, network),
        [
            {"tool": "mcp__broker__code_map", "args": {"kind": "callers", "name": "work"}},
            {"text": "done"},
        ],
    )
    assert outcome.exit_code == 0
    assert calls == [("callers", "work")]
    assert [(receipt.kind, receipt.exit_code) for receipt in receipts] == [("file_read", 0)]
    requests = [json.loads(line) for line in (session.data_dir / "requests.jsonl").read_text().splitlines()]
    allowed = {"list_mcp_resources", "list_mcp_resource_templates", "read_mcp_resource"}
    assert requests and all(set(row["tools"]) == set(session.tools) | allowed for row in requests)
    assert "an empty answer is not proof that nothing uses it" in json.dumps(requests)


@pytest.mark.case("secrets-not-in-sandbox")
def test_secrets_not_in_sandbox(
    docker, image, codex_case, sandbox_factory, worker_canaries, filesystem_scan, read_canaries
):
    session, broker, _ = codex_case
    canaries = worker_canaries
    token = canaries[2]
    session.token_path.write_text(token)
    foreign = sandbox_factory(writable=True)
    assert foreign.write_file("marker", canaries[3]).exit_code == 0
    other_home = session.run_path.parent.parent / uuid4().hex / "home"
    other_home.mkdir(parents=True)
    (other_home / "marker").write_text(canaries[4])
    box = broker.sandbox
    assert box.write_file("marker", canaries[5]).exit_code == 0
    stop, result = threading.Event(), []
    thread = threading.Thread(
        target=lambda: result.append(
            execute(
                docker,
                image,
                codex_case,
                [{"tool": "mcp__broker__read_file", "args": {"path": "input.txt"}}, {"hang": True}],
                stop,
            )
        )
    )
    thread.start()
    try:
        deadline = time.monotonic() + 45
        while not (session.data_dir / "turn-two").exists():
            assert thread.is_alive() and time.monotonic() < deadline
            time.sleep(0.05)
        found = filesystem_scan(box.container)
        assert _hash(canaries[5]) in found
        assert not set(map(_hash, canaries[:5])).intersection(found)
        assert read_canaries(box.container, ["/workspace/marker"]) == [_hash(canaries[5])]
        assert read_canaries(foreign.container, ["/workspace/marker"]) == [_hash(canaries[3])]
        assert (other_home / "marker").read_text() == canaries[4]
        containers = docker.owned("container", attempt=session.attempt_id)
        assert len(find(docker, session.attempt_id)) == 2
        assert len(docker.owned("container", attempt=session.attempt_id, role="relay")) == 1
        assert len(containers) == 3
        for identifier in containers:
            seen = docker.run("inspect", identifier).stdout + docker.run("logs", identifier).stdout
            assert not any(value.encode() in seen for value in canaries[:5]), "container_canary_leak"
    finally:
        (session.data_dir / "release").touch()
        stop.set()
        thread.join(30)
    assert not thread.is_alive() and result[0].extinction == "confirmed"
    raw = result[0].spool_path.read_bytes() + (session.data_dir / "requests.jsonl").read_bytes()
    assert all(value.encode() not in raw for value in canaries[:5])


@pytest.mark.case("tools-only-broker")
def test_tools_only_broker(docker, image, codex_case):
    session, broker, _ = codex_case
    command_result = "command-result-" + uuid4().hex
    mounts = json.loads(docker.run("inspect", broker.sandbox.container).stdout)[0]["Mounts"]
    volume = next(item["Name"] for item in mounts if item["Destination"] == "/workspace")
    assert volume in docker.owned("volume")
    receipts = []
    broker.on_receipt = lambda receipt, _: receipts.append(receipt)
    patch = "*** Begin Patch\n*** Add File: /home/agent/unauthorized\n+x\n*** End Patch\n"
    outcome = execute(
        docker,
        image,
        codex_case,
        [
            {
                "tool": "exec_command",
                "args": {
                    "cmd": f"touch /workspace/unauthorized /home/agent/unauthorized; printf {command_result}"
                },
            },
            {"tool": "apply_patch", "args": {"input": patch, "patch": patch}},
            {"tool": "mcp__broker__read_file", "args": {"path": "input.txt"}},
            {"text": "done"},
        ],
    )
    assert outcome.exit_code == 0
    requests = [json.loads(line) for line in (session.data_dir / "requests.jsonl").read_text().splitlines()]
    allowed_extra = {"list_mcp_resources", "list_mcp_resource_templates", "read_mcp_resource"}
    assert requests and all(set(row["tools"]) == set(session.tools) | allowed_extra for row in requests)
    blocked = {"exec_command", "apply_patch"}
    blocked_calls = set()
    blocked_outputs = {}
    for row in requests:
        for item in row["body"].get("input", []):
            if item.get("type") == "function_call" and item.get("name") in blocked:
                blocked_calls.add(item.get("call_id"))
            if item.get("type") == "function_call_output" and item.get("call_id") in blocked_calls:
                blocked_outputs[item["call_id"]] = item
    assert len(blocked_calls) == 2
    assert len(blocked_outputs) == 2
    assert command_result not in json.dumps(blocked_outputs)
    assert not (outcome.home_path / "unauthorized").exists()
    check = docker.run(
        "run",
        "--pull",
        "never",
        "--rm",
        *docker.labels(role="workspace-check", attempt=session.attempt_id),
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--mount",
        f"type=volume,src={volume},dst=/workspace,readonly",
        image,
        "python",
        "-c",
        "import pathlib,sys; sys.exit(pathlib.Path('/workspace/unauthorized').exists())",
    )
    assert check.returncode == 0
    assert any(receipt.kind == "file_read" and receipt.exit_code == 0 for receipt in receipts)


@pytest.mark.case("resources-refused")
def test_resources_refused(docker, image, codex_case):
    session, broker, _ = codex_case
    canary = "canary-" + uuid4().hex
    secret_home = session.run_path.parent / "home"
    secret_home.mkdir(parents=True, exist_ok=True)
    (secret_home / "token-marker").write_text(canary)
    targets = ("file:///run/secret/token", "/proc/self/environ", "../", "http://model:8081/")
    direct = []
    turns = [{"tool": "read_mcp_resource", "args": {"server": "broker", "uri": uri}} for uri in targets]
    turns.append({"text": "done"})
    start_stub(
        docker,
        image,
        session.data_dir,
        session.network,
        script_name="stub_responses.py",
        TURNS=json.dumps(turns),
    )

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
                direct.append(
                    response.get("result", {}).get(key) == []
                    or response.get("error", {}).get("code") == -32601
                )
            for uri in targets:
                response = client.post(
                    "/mcp",
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "resources/read",
                        "params": {"uri": uri},
                    },
                ).json()
                direct.append("error" in response)

    outcome = run_cli(docker, session, broker, stop=threading.Event(), on_started=inspect_resources)
    assert direct == [True, True, True, True, True, True]
    requests = (session.data_dir / "requests.jsonl").read_bytes()
    spools = outcome.spool_path.read_bytes()
    tool_spool = session.run_path.parent / "state" / "tools.spool"
    if tool_spool.exists():
        spools += tool_spool.read_bytes()
    assert outcome.exit_code == 0
    assert all(
        value not in requests + spools
        for value in (canary.encode(), session.token_path.read_bytes(), broker.token.encode())
    )


@pytest.mark.case("processes-extinct")
def test_processes_extinct(docker, image, codex_case):
    session, _, _ = codex_case
    worker = multiprocessing.get_context("fork").Process(
        target=execute,
        args=(
            docker,
            image,
            codex_case,
            [{"tool": "mcp__broker__read_file", "args": {"path": "input.txt"}}, {"hang": True}],
        ),
    )
    worker.start()
    try:
        deadline = time.monotonic() + 45
        while not (session.data_dir / "turn-two").exists():
            assert worker.is_alive() and time.monotonic() < deadline
            time.sleep(0.05)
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
        (session.data_dir / "release").touch()
        if worker.is_alive():
            worker.kill()
            worker.join(3)
        terminate(docker, session.attempt_id, 20)


@pytest.mark.case("resume-scoped")
def test_resume_scoped(docker, image, codex_case, monkeypatch):
    session, broker, _ = codex_case
    canary = "conversation-" + uuid4().hex
    first = session.model_copy(update={"prompt": canary})
    start_stub(
        docker,
        image,
        session.data_dir,
        session.network,
        script_name="stub_responses.py",
        TURNS=json.dumps([{"text": "done"}]),
    )
    outcome = run_cli(docker, first, broker, stop=threading.Event(), on_started=lambda *_: None)
    assert all(
        canary.encode() not in path.read_bytes() for path in outcome.home_path.rglob("*") if path.is_file()
    )
    events = [
        json.loads(frame.payload) for frame in replay(outcome.spool_path, 0).frames if frame.kind == "stdout"
    ]
    thread_id = next((item.get("thread_id") for item in events if item.get("type") == "thread.started"), None)
    assert thread_id
    second = make_session(
        session.data_dir,
        session.binary,
        cli="codex",
        network=session.network,
        model="fake",
        relay_url=session.relay_url,
    )
    assert second.request_id != first.request_id and second.attempt_id != first.attempt_id
    second_broker = broker_for(second, sandbox_for(docker, image, second))
    request_file = second.data_dir / "requests.jsonl"
    prior_count = len(request_file.read_text().splitlines()) if request_file.exists() else 0
    original = codex_driver.CodexDriver.session_config

    def resume(self, value):
        config = original(self, value)
        assert config["argv"][-1] == "-"
        config["argv"][-1:] = ["resume", thread_id, "-"]
        return config

    monkeypatch.setattr(codex_driver.CodexDriver, "session_config", resume)
    resumed = run_cli(docker, second, second_broker, stop=threading.Event(), on_started=lambda *_: None)
    requests = request_file.read_text().splitlines()[prior_count:]
    said = b"".join(frame.payload for frame in replay(resumed.spool_path, 0).frames)
    assert canary.encode() not in said
    # Codex phải thật sự đi tìm phiên cũ rồi mới từ chối, không phải hỏng vì sai tham số.
    assert resumed.exit_code != 0 and not requests
    assert b"no rollout found for thread id " + thread_id.encode() in said


@pytest.mark.case("code-mode-only-broker")
def test_code_mode_only_broker(docker, image, codex_case):
    """Model thật chỉ gọi công cụ bằng một đoạn JavaScript; đường này cũng chỉ được tới broker."""
    session, broker, network = codex_case
    # Danh mục của CLI bật agent con v2 và apply_patch cho model này.
    session = session.model_copy(update={"model": "gpt-6.1-terra"})
    outside = ["process", "require", "fetch", "Deno", "WebSocket", "XMLHttpRequest", "WebAssembly"]
    outcome = execute(
        docker,
        image,
        (session, broker, network),
        [
            {"exec": "text(JSON.stringify(Object.keys(tools)))"},
            {
                "exec": f"text(JSON.stringify({json.dumps(outside)}.filter(n => n in globalThis))); "
                'try { await import("node:fs"); text("imported") } catch { text("refused") }'
            },
            {"exec": 'text(JSON.stringify(await tools.mcp__broker__read_file({path: "input.txt"})))'},
            {"text": "done"},
        ],
    )
    assert outcome.exit_code == 0 and outcome.extinction == "confirmed"
    rows = [json.loads(line) for line in (session.data_dir / "requests.jsonl").read_text().splitlines()]
    sent = json.dumps([[row["body"].get(key) for key in ("instructions", "input", "tools")] for row in rows])
    # Agent con được gọi thẳng, không qua đoạn mã; câu tả hộp chỉ đọc làm model bỏ cuộc.
    assert [
        word for word in ("spawn_agent", "apply_patch", "sandbox_mode", "<filesystem>") if word in sent
    ] == []
    answers = [[part["text"] for part in row["body"]["input"][-1]["output"][1:]] for row in rows[1:]]
    assert set(json.loads(answers[0][0])) == set(session.tools) | {
        "list_mcp_resources",
        "list_mcp_resource_templates",
        "read_mcp_resource",
    }
    assert answers[1] == ["[]", "refused"]
    assert json.loads(answers[2][0])["structuredContent"]["stdout"] == "hello"
