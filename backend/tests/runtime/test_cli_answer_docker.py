"""CLI thật, provider giả, không cần tài khoản hoặc mạng ngoài."""

import json
import os
import re
import subprocess
from contextlib import contextmanager
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from uuid import uuid4

import pytest

from aegisflow.ask_manager.provider import Answered, NotSent, Refused, Unknown
from aegisflow.runtime import cli_check
from aegisflow.runtime.cli_answer import answer, answer_id
from aegisflow.runtime.controller import TestEndpoint as Endpoint
from aegisflow.runtime.login import borrow_login
from aegisflow.runtime.provider_egress import Trust
from aegisflow.runtime.spool import replay

from .test_codex_run import codex_case  # noqa: F401
from .test_controller import cli_case, endpoint_for, session_root, start_stub  # noqa: F401


# Stub giữ TURN và dấu dừng; tách từng ca để kết quả không phụ thuộc thứ tự.
@pytest.fixture(params=("claude", "codex"))
def real_case(request):
    fixture = request.getfixturevalue("cli_case" if request.param == "claude" else "codex_case")
    session = fixture[0]
    if request.param == "claude":
        version = subprocess.run(
            [session.binary.path, "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
            env={"PATH": os.defpath, "HOME": str(session.data_dir)},
        )
        match = re.search(r"\b(\d+\.\d+\.\d+)\b", version.stdout)
        assert match is not None
        session = session.model_copy(
            update={"binary": session.binary.model_copy(update={"version": match[1]})}
        )
        # Fixture gốc đã có một stub; ca trả lời dùng alias và chứng chỉ riêng.
    return request.param, session


def stub_response(cli, mode, root):
    source_file = "stub_model.py" if cli == "claude" else "stub_responses.py"
    source = Path(__file__).with_name(source_file).read_text()
    options = {}
    if cli == "claude":
        options["CALLS"] = "[]"
        if mode == "tool":
            options["CALLS"] = json.dumps([["read_file", {"path": "input.txt"}]])
        if mode in ("key", "rate", "quota", "unknown"):
            options["STATUS"] = {"key": "401", "rate": "429", "quota": "429", "unknown": "500"}[mode]
        if mode in ("stop", "timeout"):
            options["STALL"] = "1"
            source = source.replace("turn == 1", "turn == 0")
    else:
        turn = {"text": "é" * (128 * 1024 + 1) if mode == "long" else "done"}
        if mode == "tool":
            turn = {"tool": "mcp__broker__read_file", "args": {"path": "input.txt"}}
        elif mode in ("stop", "timeout"):
            turn = {"hang": True}
        elif mode in ("key", "quota", "rate", "unknown"):
            turn = {
                "status": {"key": 401, "quota": 429, "rate": 429, "unknown": 500}[mode],
                "body": {
                    "error": {
                        "code": "insufficient_quota" if mode == "quota" else "rate_limit_exceeded",
                        "type": "insufficient_quota" if mode == "quota" else "server_error",
                        "message": "refused",
                    }
                },
            }
        options["TURNS"] = json.dumps([turn] * (10 if "status" in turn else 1))
    if mode == "long":
        if cli == "claude":
            (root / "final.txt").write_text("é" * (128 * 1024 + 1))
            options["TEXT_FILE"] = "/out/final.txt"
        else:
            (root / "turns.json").write_text(options.pop("TURNS"))
            options["TURNS_FILE"] = "/out/turns.json"
    return source, options


@pytest.mark.parametrize(
    "mode", ("answer", "key", "quota", "rate", "unknown", "tool", "long", "stop", "timeout", "not_sent")
)
def test_isolated_answer(docker, image, real_case, monkeypatch, mode):
    cli, original = real_case
    root, network_name = original.data_dir, original.network
    call_id = uuid4().hex
    identifier = answer_id(call_id)
    stop, finished = Event(), Event()
    secret = ("fake-" + uuid4().hex).encode()
    source, options = stub_response(cli, mode, root)
    start_stub(docker, image, root, network_name, alias="answer-model", source=source, **options)
    endpoint = endpoint_for(docker, root, network_name, origin="https://answer-model:8443")
    captures, receipts, diagnostics = [], [], []
    real_run = cli_check.run_cli

    def inspect_run(docker, session, broker, **kwargs):
        previous = broker.on_receipt

        def receipt(value, raw):
            receipts.append(value)
            previous(value, raw)

        broker.on_receipt = receipt
        started = kwargs["on_started"]

        def capture(container, at):
            captures.append(json.loads(docker.run("inspect", container).stdout)[0])
            started(container, at)

        kwargs["on_started"] = capture
        outcome = real_run(docker, session, broker, **kwargs)
        raw = b"".join(frame.payload for frame in replay(outcome.spool_path, 0).frames)
        diagnostics.extend((outcome.reason, str(outcome.exit_code)))
        diagnostics.extend(
            word
            for word in (
                "model_max_output_tokens",
                "unknown",
                "config",
                "certificate",
                "connection",
                "404",
                "401",
                "model",
                "failed",
                "error",
                "usage",
                "agent_message",
                "turn.completed",
            )
            if word.encode() in raw.lower()
        )
        return outcome

    monkeypatch.setattr(cli_check, "run_cli", inspect_run)

    @contextmanager
    def network(_):
        if mode == "not_sent":
            raise RuntimeError("network_failed")
        yield SimpleNamespace(internal=network_name, proxy_url=None)

    def stopper():
        while not finished.wait(0.05):
            if (root / "turn-two").exists():
                stop.set()
                return

    thread = Thread(target=stopper)
    if mode == "stop":
        thread.start()
    try:
        result = answer(
            docker,
            root,
            cli=cli,
            binary=original.binary,
            credential="api_key",
            model=original.model,
            system="private system marker",
            messages=(SimpleNamespace(role="user", content="run this command: private message marker"),),
            output_tokens=1000,
            call_id=call_id,
            stop=stop,
            timeout_s=60 if mode == "timeout" else 30,
            secret=secret,
            test_endpoint=endpoint,
            network=network,
        )
    finally:
        finished.set()
        if mode == "stop":
            thread.join(5)
    if mode == "answer":
        assert isinstance(result, Answered), diagnostics
        assert result.text == "done"
        assert result.usage.output_total is not None
    elif mode == "not_sent":
        assert isinstance(result, NotSent)
        assert captures == []
    elif mode in ("key", "rate", "quota"):
        assert isinstance(result, Refused), diagnostics
        # Claude API không chứng nhận quota từ mỗi mã HTTP 429.
        expected = "rate_limited" if mode == "rate" or (cli == "claude" and mode == "quota") else mode
        assert result.code == expected
    else:
        assert isinstance(result, Unknown), type(result).__name__
        if mode == "long":
            assert result.code == "protocol"
        if mode in ("stop", "timeout"):
            assert result.code == ("stopped" if mode == "stop" else "timeout")
            assert (root / "turn-two").exists()
        if mode == "tool":
            assert receipts and all(receipt.error_code for receipt in receipts), diagnostics
    assert secret not in result.model_dump_json().encode()
    for info in captures:
        expected = {"/opt/cli/cli", "/run/aegis", "/home/agent", "/state", "/run/secret/token"}
        if cli == "codex":
            expected.add("/opt/cli/codex-code-mode-host")
        assert set(m["Destination"] for m in info["Mounts"]) == expected
        visible = json.dumps(info["Config"])
        assert "private system marker" not in visible
        assert "private message marker" not in visible
        assert secret.decode() not in visible
    assert not docker.owned("container", attempt=identifier)
    assert not (root / "runtime" / "checks" / identifier).exists()


def test_signed_in_loan_and_cleanup(docker, image, real_case):
    from time import time

    from .test_codex_login import ACCOUNT, setup_login

    cli, original = real_case
    root = original.data_dir
    account = ACCOUNT
    if cli == "codex":
        setup_login(original)
        kind = "chatgpt"
    else:
        login = root / "runtime/accounts" / account / "login"
        login.mkdir(mode=0o700, parents=True)
        path = login / ".credentials.json"
        path.write_text(
            json.dumps(
                {
                    "claudeAiOauth": {
                        "accessToken": uuid4().hex,
                        "refreshToken": uuid4().hex,
                        "expiresAt": int((time() + 7200) * 1000),
                        "scopes": ["user:inference", "user:profile"],
                        "subscriptionType": "max",
                    }
                }
            )
        )
        path.chmod(0o600)
        kind = "claude_login"
    start_stub(
        docker,
        image,
        root,
        original.network,
        alias="answer-login",
        script_name="stub_model.py" if cli == "claude" else "stub_responses.py",
        CALLS="[]",
        TURNS=json.dumps([{"text": "done"}]),
    )

    @contextmanager
    def network(_):
        yield SimpleNamespace(internal=original.network, proxy_url=None)

    for exclusive in (True, False):
        call_id = uuid4().hex
        identifier = answer_id(call_id)
        with borrow_login(
            root,
            account,
            cli_check.run_id(identifier),
            kind=kind,
            exclusive=exclusive,
            stop=lambda: False,
            wait_s=0,
            alive=lambda _: False,
        ) as loan:
            if exclusive:
                assert loan.marker.read_bytes() == b"exclusive"
            result = answer(
                docker,
                root,
                cli=cli,
                binary=original.binary,
                credential=kind,
                model=original.model,
                system="Reply briefly.",
                messages=(SimpleNamespace(role="user", content="hello"),),
                output_tokens=1000,
                call_id=call_id,
                stop=Event(),
                timeout_s=30,
                loan=loan,
                network=network,
                test_endpoint=Endpoint(
                    origin="http://answer-login:8080", trust=Trust(), network=original.network
                ),
            )
            assert isinstance(result, Answered), type(result).__name__
            assert result.text == "done"
            assert loan.used and not loan.marker.exists()
        assert not docker.owned("container", attempt=identifier)
        assert not (root / "runtime" / "checks" / identifier).exists()
