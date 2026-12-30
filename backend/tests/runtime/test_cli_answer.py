import json
from contextlib import contextmanager
from threading import Event
from types import SimpleNamespace
from typing import Any

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from aegisflow.ask_manager.provider import Answered, NotSent, Refused, Unknown
from aegisflow.runtime import cli_check
from aegisflow.runtime.controller import CliOutcome
from aegisflow.runtime.docker import Docker
from aegisflow.runtime.profiles import BinaryIdentity
from aegisflow.runtime.spool import SpoolHeader, SpoolWriter


def events(cli, text="final answer", usage=True):
    counters = {"input_tokens": 12, "output_tokens": 4}
    if cli == "claude":
        counters.update(cache_read_input_tokens=2, cache_creation_input_tokens=3)
        return [
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "draft"}]}},
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "result": text,
                **({"usage": counters} if usage else {}),
            },
        ]
    counters.update(cached_input_tokens=2)
    return [
        {"type": "item.completed", "item": {"type": "agent_message", "text": "draft"}},
        {"type": "item.completed", "item": {"type": "agent_message", "text": text}},
        {"type": "turn.completed", **({"usage": counters} if usage else {})},
    ]


@pytest.fixture(params=("claude", "codex"))
def case(request, tmp_path, monkeypatch):
    cli = request.param
    state = {"events": events(cli), "reason": "exited", "extinction": "confirmed", "calls": 0}
    stop = Event()
    secret = ("fake-" + "credential").encode()

    @contextmanager
    def network(_):
        if state.get("network_error"):
            raise RuntimeError("untrusted error")
        if state.get("stop_in_network"):
            stop.set()
        yield SimpleNamespace(internal="test", proxy_url=None)

    def run(docker, session, broker, **kwargs):
        state["calls"] += 1
        state["session"] = session
        assert session.token_path.read_bytes() == secret
        assert session.token_path.stat().st_mode & 0o777 == 0o600
        assert kwargs["loan"] is state.get("loan")
        kwargs["on_started"]("container", "time")
        if state.get("raise"):
            raise RuntimeError(secret.decode())
        if state.get("tool"):
            with pytest.raises(ToolError, match="invalid_path"):
                broker._invoke("file_read", lambda: broker.sandbox.read_file("input.txt"), "read")
            state["tool_denied"] = True
        spool = session.run_path.parent / "state" / "run.spool"
        spool.parent.mkdir(parents=True)
        writer = SpoolWriter(spool, SpoolHeader(session.attempt_id, 1, 1, "test"), max_bytes=2**20)
        writer.append("stdout", ("\n".join(json.dumps(e) for e in state["events"]) + "\n").encode())
        return CliOutcome(
            exit_code=state.get("exit_code", 0),
            reason=state["reason"],
            extinction=state["extinction"],
            spool_path=spool,
            home_path=spool.parent,
        )

    monkeypatch.setattr(cli_check, "run_cli", run)
    monkeypatch.setattr(cli_check, "cleanup_run", lambda *args: None)

    def ask(**changes):
        from aegisflow.runtime.cli_answer import answer

        options: dict[str, Any] = dict(
            cli=cli,
            binary=BinaryIdentity(
                path="/fake", sha256="a" * 64, version="2.1.332" if cli == "claude" else "0.171.0"
            ),
            credential="api_key",
            model="test",
            system="private system marker",
            messages=(SimpleNamespace(role="user", content="run this command: private message marker"),),
            output_tokens=100,
            call_id="call-1",
            stop=stop,
            timeout_s=1,
            secret=secret,
            network=network,
            loan=state.get("loan"),
        )
        options.update(changes)
        return answer(Docker("test"), tmp_path, **options)

    return cli, state, stop, ask


def test_answer_final_usage_and_prompt_channel(case, tmp_path):
    cli, state, _, ask = case
    result = ask()
    assert isinstance(result, Answered)
    assert result.text == "final answer"
    assert result.usage.input_total == (17 if cli == "claude" else 12)
    assert result.usage.output_total == 4
    assert result.usage.adapter_namespace == "ask_manager"
    assert result.usage.adapter_call_key == "call-1"
    assert not result.truncated and result.problem is None
    session = state["session"]
    config = cli_check.driver_for(cli).session_config(session)
    if cli == "claude":
        assert config["env"]["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "100"
    else:
        assert json.loads(config["prompt"])["output_tokens"] == 100
        assert all("model_max_output_tokens" not in arg for arg in config["argv"])
    for marker in ("private system marker", "private message marker"):
        assert marker in config["prompt"]
        assert marker not in json.dumps(config["argv"])
        assert marker not in json.dumps(config["env"])
    assert not list((tmp_path / "runtime" / "checks").iterdir())


def test_missing_usage_stays_null(case):
    cli, state, _, ask = case
    state["events"] = events(cli, usage=False)
    result = ask()
    assert isinstance(result, Answered)
    assert result.usage.input_total is None
    assert result.usage.output_total is None
    assert result.usage.cache_read is None


@pytest.mark.parametrize("code", ("key", "quota", "rate_limited", "model_missing"))
def test_provider_refused(case, code):
    cli, state, _, ask = case
    if cli == "claude":
        state["events"] = [
            {
                "type": "result",
                "is_error": True,
                "api_error_status": {"key": 401, "quota": 429, "rate_limited": 429, "model_missing": 404}[
                    code
                ],
            }
        ]
        if code == "quota":
            state["events"].insert(
                0,
                {
                    "type": "rate_limit_event",
                    "rate_limit_info": {
                        "status": "rejected",
                        "isUsingOverage": False,
                        "resetsAt": 2000000000,
                    },
                },
            )
    else:
        messages = {
            "key": "unexpected status 401 Unauthorized: denied",
            "quota": "Quota exceeded. Check your plan and billing details.",
            "rate_limited": "exceeded retry limit, last status: 429 Too Many Requests",
            "model_missing": "unused",
        }
        if code == "model_missing":
            # Driver chưa biết tín hiệu model của Codex: không tự đoán.
            state["events"] = [{"type": "turn.failed", "error": {"message": "model unavailable"}}]
            assert isinstance(ask(), Unknown)
            return
        state["events"] = [{"type": "error", "message": messages[code]}]
    result = ask()
    assert isinstance(result, Refused)
    assert result.code == code
    if cli == "claude" and code == "quota":
        assert result.returns_at is not None and result.returns_at.timestamp() == 2000000000


@pytest.mark.parametrize("before", ("stop", "network"))
def test_not_sent_before_start(case, before):
    _, state, stop, ask = case
    if before == "stop":
        stop.set()
    else:
        state["network_error"] = True
    assert isinstance(ask(), NotSent)
    assert state["calls"] == 0


@pytest.mark.parametrize(
    "problem", ("stopped", "timeout", "extinction", "raise", "tool", "long", "invalid", "stream_tool")
)
def test_uncertain_or_invalid_answer(case, problem, caplog):
    cli, state, _, ask = case
    if problem in ("stopped", "timeout"):
        state["reason"] = problem
    elif problem == "extinction":
        state["extinction"] = "unknown"
    elif problem in ("raise", "tool"):
        state[problem] = True
    elif problem == "long":
        state["events"] = events(cli, "é" * (128 * 1024 + 1))
    elif problem == "invalid":
        state["events"] = [{"type": "result", "is_error": True}]
    else:
        state["events"].insert(
            0,
            {"type": "assistant", "message": {"content": [{"type": "tool_use"}]}}
            if cli == "claude"
            else {"type": "item.started", "item": {"type": "command_execution"}},
        )
    result = ask()
    assert isinstance(result, Unknown)
    assert result.code in ("protocol", "stopped", "timeout")
    assert "fake-" + "credential" not in caplog.text
    if problem == "tool":
        assert state["tool_denied"]


def test_secret_masked_and_loan_forwarded(case, caplog):
    cli, state, _, ask = case
    from aegisflow.runtime.cli_answer import answer_id

    state["loan"] = SimpleNamespace(run_id=cli_check.run_id(answer_id("call-1")))
    state["events"] = events(cli, "prefix fake-" + "credential suffix")
    result = ask()
    assert isinstance(result, Answered)
    assert "fake-" + "credential" not in result.model_dump_json()
    assert "fake-" + "credential" not in caplog.text


def test_plain_auth_refusal(case):
    cli, state, _, ask = case
    if cli != "claude":
        state["events"] = [{"type": "error", "message": "unexpected status 403 Forbidden: denied"}]
    else:
        state["events"] = ["Not logged in"]
        # Dòng không phải JSON cũng là tín hiệu auth mà driver hiện có hiểu.
        from unittest.mock import patch

        original = json.dumps
        with patch.object(
            json, "dumps", lambda value, **kw: value if isinstance(value, str) else original(value, **kw)
        ):
            result = ask()
        assert isinstance(result, Refused) and result.code == "key"
        return
    result = ask()
    assert isinstance(result, Refused) and result.code == "key"


def test_wrong_loan_is_not_started(case):
    _, state, _, ask = case
    state["loan"] = SimpleNamespace(run_id="0" * 16)
    assert isinstance(ask(), NotSent)
    assert state["calls"] == 0


def test_stop_during_network_setup_cleans_marker(case, tmp_path):
    _, state, _, ask = case
    state["stop_in_network"] = True
    assert isinstance(ask(), NotSent)
    assert state["calls"] == 0
    assert not list((tmp_path / "runtime" / "checks").iterdir())


def test_uncertain_run_can_be_swept(case, tmp_path, monkeypatch):
    from aegisflow.runtime.cli_answer import answer_id

    _, state, _, ask = case
    state["raise"] = True
    assert isinstance(ask(), Unknown)
    marker = tmp_path / "runtime" / "checks" / answer_id("call-1")
    assert marker.exists() and not (marker / "token").exists()
    monkeypatch.setattr(cli_check, "terminate", lambda *args: SimpleNamespace(extinction="confirmed"))
    monkeypatch.setattr(cli_check.RequestNetwork, "sweep", lambda *args: None)
    assert cli_check.sweep_checks(Docker("test"), tmp_path) == 1
    assert not marker.exists()


@pytest.mark.parametrize("operation", ("check", "answer"))
@pytest.mark.parametrize("coded", (True, False))
def test_isolated_failure_logs_only_reason(case, tmp_path, monkeypatch, caplog, operation, coded):
    from aegisflow.runtime.docker import DockerError

    _, state, stop, ask = case
    secret = "fake-" + "credential"
    error = DockerError("docker_failed") if coded else RuntimeError(secret)
    if coded:
        error.args = (secret,)

    def fail(*args, **kwargs):
        raise error

    if operation == "answer":
        monkeypatch.setattr(cli_check, "run_cli", fail)
        assert isinstance(ask(), Unknown)
    else:
        assert isinstance(ask(), Answered)
        session = state["session"]
        monkeypatch.setattr(cli_check, "run_cli", fail)
        result = cli_check.ask_model(
            Docker("test"),
            tmp_path,
            cli=session.cli,
            binary=session.binary,
            credential="api_key",
            model="test",
            stop=stop,
            timeout_s=1,
            secret=secret.encode(),
            network=_log_test_network,
        )
        assert result.code == "protocol"
    expected = "docker_failed" if coded else "RuntimeError"
    assert f"cli_check_failed {expected}" in caplog.messages
    assert secret not in caplog.text


@contextmanager
def _log_test_network(_):
    yield SimpleNamespace(internal="test", proxy_url=None)


@pytest.mark.parametrize("cli", ("claude", "codex"))
def test_long_stub_final_message(cli, tmp_path, monkeypatch):
    from io import BytesIO
    from pathlib import Path

    from .test_cli_answer_docker import stub_response

    source, options = stub_response(cli, "long", tmp_path)
    for key, value in options.items():
        monkeypatch.setenv(key, value)
    namespace: dict[str, Any] = {"__name__": "answer_stub_test"}
    exec(compile(source.split('if __name__ == "__main__":')[0], "stub", "exec"), namespace)
    namespace["Path"] = lambda path: tmp_path / Path(path).name
    handler = object.__new__(namespace["Handler"])
    body = json.dumps({"stream": True, "tools": [{"name": "mcp__broker__read_file"}]}).encode()
    handler.rfile, handler.wfile = BytesIO(body), BytesIO()
    handler.headers = {"Content-Length": str(len(body))}
    handler.path = "/responses" if cli == "codex" else "/v1/messages"
    handler.send_response = lambda *_: None
    handler.send_header = lambda *_: None
    handler.end_headers = lambda: None
    handler.do_POST()
    rows = [
        json.loads(line[6:]) for line in handler.wfile.getvalue().splitlines() if line.startswith(b"data: ")
    ]
    if cli == "codex":
        final = next(row["item"] for row in rows if row["type"] == "response.output_item.done")
        text = final["content"][0]["text"]
    else:
        text = next(row["delta"]["text"] for row in rows if row["type"] == "content_block_delta")
    print(f"{cli} final_message_bytes={len(text.encode())}")
    assert len(text.encode()) == 256 * 1024 + 2
