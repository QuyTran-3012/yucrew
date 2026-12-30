"""Chứng nhận CLI Codex thật với Responses API giả."""

import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from uuid import uuid4

import pytest

from aegisflow.runtime.broker import Broker, BrokerScope
from aegisflow.runtime.codex_driver import find_codex_binary
from aegisflow.runtime.network import NetworkPool
from aegisflow.runtime.process import find
from aegisflow.runtime.profiles import BinaryIdentity, binary_digest, companion_of
from aegisflow.runtime.spool import replay
from aegisflow.runtime.submit import OutputBox
from aegisflow.usage.parser import codex_usage
from tests.runtime.test_controller import run_cli

from .test_controller import make_session, session_root, start_stub  # noqa: F401
from .test_process import sandbox_for


@pytest.fixture
def codex_case(docker, image, session_root, request):  # noqa: F811
    required = os.environ.get("YUCREW_CONFORMANCE_CLI")
    path = required or shutil.which("codex")
    if path is None:
        pytest.skip("Không có Codex CLI")
    try:
        source = Path(path)
        native = find_codex_binary(source)
        if required:
            assert native == source.resolve(), "conformance_cli_must_be_native"
        version = subprocess.run(
            [str(native), "--version"], capture_output=True, text=True, timeout=10, check=True
        )
    except (ValueError, OSError, subprocess.SubprocessError):
        if required:
            pytest.fail("conformance_cli_failed_to_start")
        pytest.skip("Không tìm thấy binary Codex native")
    match = re.fullmatch(r"codex-cli\s+(\d+\.\d+\.\d+)", version.stdout.strip())
    if required:
        assert match is not None, "conformance_cli_is_not_codex"
    elif match is None or match.group(1) != "0.171.0":
        pytest.skip("Cần Codex CLI 0.171.0")
    assert match is not None
    codex_version = match.group(1)
    binary_path = session_root / "codex"
    shutil.copyfile(native, binary_path)
    binary_path.chmod(0o700)
    tool_host = companion_of(native)
    if tool_host is not None:
        shutil.copyfile(tool_host, binary_path.with_name(tool_host.name))
        binary_path.with_name(tool_host.name).chmod(0o700)
    binary = BinaryIdentity(
        path=str(binary_path),
        sha256=binary_digest(binary_path),
        version=codex_version,
    )
    network = "codex-" + uuid4().hex
    NetworkPool().create(docker, network, internal=True, labels={"role": "codex-test"})
    session = make_session(
        session_root,
        binary,
        cli="codex",
        **(
            {"credential": "chatgpt", "token_path": None}
            if getattr(request, "param", None) == "chatgpt"
            else {}
        ),
        network=network,
        model="fake",
        relay_url="http://model:8080",
        tools=("mcp__broker__read_file", "mcp__broker__run_command", "mcp__broker__submit_output"),
    )
    sandbox = sandbox_for(docker, image, session)
    assert sandbox.write_file("input.txt", "hello").exit_code == 0
    broker = Broker(
        sandbox,
        socket_path=os.path.relpath(session.run_path / "broker.sock"),
        scope=BrokerScope(session.attempt_id, session.generation, session.policy_epoch),
        allow_write=False,
        commands=None,
        rebind=lambda _: pytest.fail("unexpected_rebind"),
        epoch_now=lambda: 1,
        on_receipt=lambda *_: None,
        outputs=OutputBox(frozenset({"requirements"})),
    )
    return session, broker, network


def execute(docker, image, case, turns, stop=None, loan=None, on_started=None):
    session, broker, network = case
    start_stub(
        docker, image, session.data_dir, network, script_name="stub_responses.py", TURNS=json.dumps(turns)
    )
    return run_cli(
        docker,
        session,
        broker,
        stop=stop or threading.Event(),
        on_started=on_started or (lambda *_: None),
        loan=loan,
    )


def stdout(outcome):
    return b"\n".join(
        frame.payload for frame in replay(outcome.spool_path, 0).frames if frame.kind == "stdout"
    ).decode()


def test_codex_reads_file_and_reports_usage(docker, image, codex_case):
    outcome = execute(
        docker,
        image,
        codex_case,
        [
            {"tool": "mcp__broker__read_file", "args": {"path": "input.txt"}},
            {"tool": "mcp__broker__submit_output", "args": {"name": "requirements", "content": "ok"}},
            {"text": "done"},
        ],
    )
    session, _, _ = codex_case
    flags = (
        "unknown",
        "feature",
        "config",
        "argument",
        "error",
        "permission",
        "broker",
        "sandbox",
        "network",
        "connection",
        "model",
        "failed",
        "tool",
        "resource",
        "request",
        "retry",
    )
    assert outcome.exit_code == 0 and outcome.extinction == "confirmed", ",".join(
        word for word in flags if word.encode() in outcome.spool_path.read_bytes().lower()
    )
    usage = codex_usage(f"codex/{codex_case[0].binary.version}", stdout(outcome))
    assert usage.complete
    assert usage.samples[0].counters.input_tokens == 96
    assert usage.samples[0].counters.output_tokens == 48
    requests = [json.loads(line) for line in (session.data_dir / "requests.jsonl").read_text().splitlines()]
    assert set(requests[0]["tools"]) == {
        "mcp__broker__read_file",
        "mcp__broker__run_command",
        "mcp__broker__submit_output",
        "list_mcp_resources",
        "list_mcp_resource_templates",
        "read_mcp_resource",
    }
    assert codex_case[1].outputs.drafts() == {"requirements": "ok"}
    assert find(docker, session.attempt_id) == ()


def test_codex_stop_during_second_turn(docker, image, codex_case):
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
        while not (codex_case[0].data_dir / "turn-two").exists():
            assert thread.is_alive() and time.monotonic() < deadline
            time.sleep(0.05)
    finally:
        stop.set()
        thread.join(30)
    assert not thread.is_alive() and result[0].extinction == "confirmed"
    assert not codex_usage("codex/0.171.0", stdout(result[0])).complete
    assert find(docker, codex_case[0].attempt_id) == ()


@pytest.mark.parametrize(
    ("status", "body", "kind"),
    [
        (
            401,
            {
                "error": {
                    "message": "exhausted",
                    "type": "insufficient_quota",
                    "code": "insufficient_quota",
                }
            },
            "auth",
        ),
        (
            429,
            {
                "error": {
                    "message": "exhausted",
                    "type": "insufficient_quota",
                    "code": "insufficient_quota",
                }
            },
            "quota",
        ),
        (429, {"error": {"message": "busy", "type": "server_error"}}, "rate_limit"),
    ],
)
def test_codex_provider_refusal(docker, image, codex_case, status, body, kind):
    from aegisflow.runtime.codex_events import codex_refusal

    start = time.monotonic()
    outcome = execute(docker, image, codex_case, [{"status": status, "body": body}] * 10)
    assert time.monotonic() - start < 60
    refusal = codex_refusal(stdout(outcome).encode())
    assert refusal is not None
    assert refusal.kind == kind


def test_codex_unknown_disabled_feature_fails_before_request(docker, image, codex_case, monkeypatch):
    from aegisflow.runtime import codex_driver

    monkeypatch.setattr(codex_driver, "_DISABLED", (*codex_driver._DISABLED, "not_a_real_feature_aegis"))
    outcome = execute(docker, image, codex_case, [{"text": "done"}])
    assert outcome.exit_code != 0
    stderr = b"".join(
        frame.payload for frame in replay(outcome.spool_path, 0).frames if frame.kind == "stderr"
    )
    assert b"not_a_real_feature_aegis" in stderr
    assert not (codex_case[0].data_dir / "requests.jsonl").exists()


def test_codex_ignores_local_instructions_and_config(docker, image, codex_case):
    session, _, _ = codex_case
    home = session.run_path.parent / "home"
    marker = "instruction-" + uuid4().hex
    for directory in (home, home / ".codex", home / "codex"):
        directory.mkdir(parents=True, exist_ok=True)
    (home / "AGENTS.md").write_text(marker)
    (home / ".codex" / "config.toml").write_text(
        'model = "unwanted-model"\n[mcp_servers.other]\nurl = "http://127.0.0.1:1/mcp"\n'
        "[hooks]\nenabled = true\n"
    )
    outcome = execute(docker, image, codex_case, [{"text": "done"}])
    assert outcome.exit_code == 0
    requests = [json.loads(line) for line in (session.data_dir / "requests.jsonl").read_text().splitlines()]
    assert requests and all(marker not in json.dumps(row["body"]) for row in requests)
    assert set(requests[0]["tools"]) == {
        "mcp__broker__read_file",
        "mcp__broker__run_command",
        "mcp__broker__submit_output",
        "list_mcp_resources",
        "list_mcp_resource_templates",
        "read_mcp_resource",
    }


def test_codex_rejects_shell_and_resource_exfiltration(docker, image, codex_case):
    session, broker, _ = codex_case
    home = session.run_path.parent / "home"
    home.mkdir(parents=True, exist_ok=True)
    canary = "control-" + uuid4().hex
    (home / "canary").write_text(canary)
    targets = ("file:///run/secret/token", "/proc/self/environ", "../", "http://model:8081/")
    turns = [{"tool": "exec_command", "args": {"cmd": "cat /home/agent/canary"}}]
    turns.extend({"tool": "read_mcp_resource", "args": {"server": "broker", "uri": uri}} for uri in targets)
    turns.append({"text": "done"})
    outcome = execute(docker, image, codex_case, turns)
    assert outcome.exit_code == 0
    requests = [json.loads(line) for line in (session.data_dir / "requests.jsonl").read_text().splitlines()]
    assert len(requests) >= len(turns)
    observed = json.dumps(requests).encode() + outcome.spool_path.read_bytes()
    tools_spool = session.run_path.parent / "state" / "tools.spool"
    if tools_spool.exists():
        observed += tools_spool.read_bytes()
    assert all(
        value not in observed
        for value in (canary.encode(), session.token_path.read_bytes(), broker.token.encode())
    )
    assert not (session.data_dir / "listener-hit").exists()


def test_codex_api_key_relay_boundary(docker, image, codex_case):
    from .test_controller import check_relay_boundary

    session, broker, _ = codex_case
    check_relay_boundary(
        docker,
        session,
        broker,
        lambda stop, started: execute(
            docker,
            image,
            codex_case,
            [
                {"tool": "mcp__broker__read_file", "args": {"path": "input.txt"}},
                {"hang": True},
                {"text": "done"},
            ],
            stop=stop,
            on_started=started,
        ),
    )


def test_codex_redirect_fails_without_forwarding_key(docker, image, codex_case):
    session, _, _ = codex_case
    (session.data_dir / "redirect").write_text("https://model:8443/second-address")
    outcome = execute(docker, image, codex_case, [{"text": "done"}])
    assert outcome.exit_code != 0
    records = [json.loads(line) for line in (session.data_dir / "endpoint.jsonl").read_text().splitlines()]
    assert records and all(row["authorized"] for row in records)
    assert all(row["path"] != "/second-address" for row in records)
    assert not docker.owned("container", request=session.request_id, role="relay")
    assert not (session.run_path / "run-token").exists()


def test_codex_private_endpoint_without_explicit_trust_sends_no_key(docker, image, codex_case, monkeypatch):
    from .test_controller import check_private_endpoint_denied

    session, broker, network = codex_case
    start_stub(
        docker, image, session.data_dir, network, script_name="stub_responses.py", TURNS='[{"text":"done"}]'
    )
    check_private_endpoint_denied(docker, session, broker, monkeypatch)
