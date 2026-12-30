import json
from contextlib import contextmanager
from threading import Event
from types import SimpleNamespace

import pytest

from aegisflow.runtime.cli_check import ask_model, sweep_checks
from aegisflow.runtime.controller import CliOutcome
from aegisflow.runtime.docker import Docker
from aegisflow.runtime.profiles import BinaryIdentity
from aegisflow.runtime.spool import SpoolHeader, SpoolWriter

from .test_controller import cli_case, endpoint_for, session_root  # noqa: F401, F811


@pytest.fixture
def harness(tmp_path, monkeypatch):
    from aegisflow.runtime import cli_check

    state = {"stdout": b'{"type":"result","is_error":false}\n', "reason": "exited", "extinction": "confirmed"}
    binary = BinaryIdentity(path="/fake", sha256="a" * 64, version="test")

    @contextmanager
    def network(_):
        yield SimpleNamespace(internal="test", proxy_url=None)

    def run(docker, session, broker, **kwargs):
        assert session.token_path.read_bytes() == b"fake" + b"-credential"
        assert session.token_path.stat().st_mode & 0o777 == 0o600
        assert session.token_path.parent.stat().st_mode & 0o777 == 0o700
        spool = session.run_path.parent / "state" / "run.spool"
        spool.parent.mkdir(parents=True)
        writer = SpoolWriter(spool, SpoolHeader(session.attempt_id, 1, 1, "test"), max_bytes=10000)
        writer.append("stdout", state["stdout"])
        return CliOutcome(
            exit_code=0,
            reason=state["reason"],
            extinction=state["extinction"],
            spool_path=spool,
            home_path=spool.parent,
        )

    monkeypatch.setattr(cli_check, "run_cli", run)
    monkeypatch.setattr(cli_check, "cleanup_run", lambda *args: None)

    def ask():
        return ask_model(
            Docker("test"),
            tmp_path,
            cli="claude",
            binary=binary,
            credential="api_key",
            model="test",
            stop=Event(),
            timeout_s=1,
            secret=b"fake" + b"-credential",
            check_id="check" + "a" * 32,
            network=network,
        )

    return state, ask


def test_success_and_cleanup(harness, tmp_path):
    _, ask = harness
    assert ask().code == "ok"
    assert not list((tmp_path / "runtime" / "checks").iterdir())
    assert len(list((tmp_path / "runtime").iterdir())) == 1


@pytest.mark.parametrize(("status", "expected"), [(401, "key"), (404, "model_missing"), (429, "protocol")])
def test_refusal_codes(harness, status, expected):
    state, ask = harness
    state["stdout"] = (
        json.dumps({"type": "result", "is_error": True, "api_error_status": status}).encode() + b"\n"
    )
    assert ask().code == expected


def test_timeout_and_unknown_extinction_removes_token(harness, tmp_path):
    state, ask = harness
    state.update(reason="timeout", extinction="unknown")
    assert ask().code == "timeout"
    folder = next((tmp_path / "runtime" / "checks").iterdir())
    assert not (folder / "token").exists()


def test_sweep_rejects_unsafe_names(tmp_path):
    checks = tmp_path / "runtime" / "checks"
    checks.mkdir(parents=True)
    (checks / "wrong").mkdir()
    (checks / ("check" + "f" * 32)).symlink_to(checks / "wrong", target_is_directory=True)
    assert sweep_checks(Docker("test"), tmp_path) == 0
    assert len(list(checks.iterdir())) == 2


def test_confirmed_quota(harness):
    state, ask = harness
    state["stdout"] = (
        b'{"type":"rate_limit_event","rate_limit_info":{"status":"rejected",'
        b'"isUsingOverage":false}}\n'
        b'{"type":"result","is_error":true,"api_error_status":429}\n'
    )
    assert ask().code == "quota"


def test_failed_result_and_stopped(harness):
    state, ask = harness
    state["stdout"] = b'{"type":"result","is_error":true}\n'
    assert ask().code == "protocol"
    state.update(stdout=b'{"type":"result","is_error":false}\n', reason="stopped")
    assert ask().code == "protocol"


def test_sweep_respects_lock_and_cleans(tmp_path, monkeypatch):
    import fcntl
    import os

    from aegisflow.runtime import cli_check

    identifier = "check" + "b" * 32
    folder = tmp_path / "runtime" / "checks" / identifier
    folder.mkdir(parents=True)
    lock = os.open(folder / "lock", os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX)
    (folder / "token").write_bytes(b"fake" + b"-credential")
    calls = []
    monkeypatch.setattr(cli_check, "terminate", lambda *args: SimpleNamespace(extinction="confirmed"))
    monkeypatch.setattr(cli_check.RequestNetwork, "sweep", lambda *args: calls.append("network"))
    monkeypatch.setattr(cli_check, "cleanup_run", lambda *args: calls.append("run"))
    try:
        assert sweep_checks(Docker("test"), tmp_path) == 0
        assert (folder / "token").exists()
        fcntl.flock(lock, fcntl.LOCK_UN)
        assert sweep_checks(Docker("test"), tmp_path) == 1
        assert not folder.exists()
        assert calls == ["network", "run"]
    finally:
        os.close(lock)


def test_real_claude_api_key_and_tools(docker, cli_case, caplog):  # noqa: F811

    original, _, stub, _ = cli_case
    secret = original.token_path.read_bytes()
    identifier = "check" + "c" * 32
    captured = []
    relays = []
    receipts = []
    from aegisflow.runtime import cli_check

    real_run = cli_check.run_cli

    def inspect_run(docker, session, broker, **kwargs):
        broker.on_receipt = lambda receipt, _: receipts.append(receipt)
        started = kwargs["on_started"]

        def capture(container, at):
            captured.append(docker.run("inspect", container).stdout)
            relays.extend(
                docker.run("inspect", relay).stdout
                for relay in docker.owned("container", request=session.request_id, role="relay")
            )
            started(container, at)

        kwargs["on_started"] = capture
        return real_run(docker, session, broker, **kwargs)

    from unittest.mock import patch

    @contextmanager
    def network(_):
        yield SimpleNamespace(internal=original.network, proxy_url=None)

    with patch.object(cli_check, "run_cli", inspect_run):
        result = ask_model(
            docker,
            original.data_dir,
            cli="claude",
            binary=original.binary,
            credential="api_key",
            model=original.model,
            stop=Event(),
            timeout_s=60,
            secret=secret,
            check_id=identifier,
            network=network,
            test_endpoint=endpoint_for(docker, original.data_dir, original.network),
        )
    assert result.code == "ok"
    assert captured
    assert {(r.kind, r.error_code) for r in receipts} == {
        ("file_read", "invalid_path"),
        ("command", "tool_failed"),
    }
    info = json.loads(captured[0])[0]
    assert relays
    relay = json.loads(relays[0])[0]
    assert any(
        m["Destination"] == "/run/provider-key" and m["Source"].endswith("/token") for m in relay["Mounts"]
    )
    assert all(secret not in entry.encode() for entry in info["Config"]["Env"])
    records = [json.loads(line) for line in (original.data_dir / "endpoint.jsonl").read_text().splitlines()]
    assert records and all(record["authorized"] for record in records)
    assert secret not in docker.run("logs", stub).stdout
    assert secret not in result.model_dump_json().encode()
    assert secret not in caplog.text.encode()
    assert not (original.data_dir / "runtime" / "checks" / identifier).exists()
    assert not docker.owned("container", attempt=identifier)


def test_killed_check_is_swept(docker, image, session_root):  # noqa: F811
    import multiprocessing
    import os
    import signal
    import time
    from uuid import uuid4

    from aegisflow.runtime.network import NetworkPool, RequestNetwork

    from .test_controller import real_binary, start_stub

    binary = real_binary(session_root)
    source_network = "cli-" + uuid4().hex
    NetworkPool().create(docker, source_network, internal=True, labels={"role": "cli-test"})
    secret = ("fake-" + uuid4().hex).encode()
    (session_root / "token").write_bytes(secret)
    stub = start_stub(docker, image, session_root, source_network, STALL="1")
    identifier = "check" + uuid4().hex

    @contextmanager
    def network(check_id):
        net = RequestNetwork(docker, check_id, (), pool=NetworkPool())
        try:
            net.start()
            docker.run("network", "connect", "--alias", "model", net.internal, stub)
            yield net
        finally:
            net.close()

    def child():
        ask_model(
            docker,
            session_root,
            cli="claude",
            binary=binary,
            credential="api_key",
            model="claude-sonnet-4-6",
            stop=Event(),
            timeout_s=90,
            secret=secret,
            check_id=identifier,
            network=network,
            test_endpoint=endpoint_for(docker, session_root, source_network),
        )

    process = multiprocessing.get_context("fork").Process(target=child)
    process.start()
    try:
        deadline = time.monotonic() + 45
        while not (session_root / "turn-two").exists():
            assert process.is_alive() and time.monotonic() < deadline
            time.sleep(0.1)
        assert sweep_checks(docker, session_root) == 0
        assert process.pid is not None
        os.kill(process.pid, signal.SIGKILL)
        process.join(10)
        assert process.exitcode == -signal.SIGKILL
        for net_id in docker.owned("network", request=identifier):
            info = json.loads(docker.run("network", "inspect", net_id).stdout)[0]
            if stub in info["Containers"]:
                docker.run("network", "disconnect", net_id, stub)
        assert sweep_checks(docker, session_root) == 1
        assert not docker.owned("container", attempt=identifier)
        assert not docker.owned("network", request=identifier)
        assert not (session_root / "runtime" / "checks" / identifier).exists()
        assert not cli_check_run_path(session_root, identifier).exists()
    finally:
        if process.is_alive():
            process.kill()
            process.join(10)
        sweep_checks(docker, session_root)


def cli_check_run_path(root, identifier):
    import hashlib

    return root / "runtime" / hashlib.sha256(identifier.encode()).hexdigest()[:16]


@pytest.mark.parametrize(("status", "expected"), [("401", "key"), ("404", "model_missing"), ("429", "quota")])
def test_real_claude_status(docker, image, session_root, status, expected):  # noqa: F811
    from time import time
    from uuid import uuid4

    from aegisflow.runtime.cli_check import run_id
    from aegisflow.runtime.controller import TestEndpoint as Endpoint
    from aegisflow.runtime.login import borrow_login
    from aegisflow.runtime.network import NetworkPool
    from aegisflow.runtime.provider_egress import Trust

    from .test_controller import real_binary, start_stub

    binary = real_binary(session_root)
    name = "cli-" + uuid4().hex
    NetworkPool().create(docker, name, internal=True, labels={"role": "cli-test"})
    secret = ("fake-" + uuid4().hex).encode()
    (session_root / "token").write_bytes(secret)
    start_stub(docker, image, session_root, name, STATUS=status)

    @contextmanager
    def network(_):
        yield SimpleNamespace(internal=name, proxy_url=None)

    identifier = "check" + uuid4().hex
    account = uuid4().hex
    folder = session_root / "runtime/accounts" / account / "login"
    folder.mkdir(mode=0o700, parents=True)
    credential = folder / ".credentials.json"
    credential.write_text(
        json.dumps(
            {
                "claudeAiOauth": {
                    "accessToken": secret.decode(),
                    "refreshToken": uuid4().hex,
                    "expiresAt": int((time() + 7200) * 1000),
                    "scopes": ["user:inference", "user:profile"],
                    "subscriptionType": "max",
                }
            }
        )
    )
    credential.chmod(0o600)
    with borrow_login(
        session_root,
        account,
        run_id(identifier),
        kind="claude_login",
        stop=lambda: False,
        wait_s=0,
        alive=lambda _: False,
    ) as loan:
        result = ask_model(
            docker,
            session_root,
            cli="claude",
            binary=binary,
            credential="claude_login",
            model="claude-sonnet-4-6",
            stop=Event(),
            timeout_s=30,
            loan=loan,
            check_id=identifier,
            network=network,
            test_endpoint=Endpoint(origin="http://model:8080", trust=Trust(), network=name),
        )
    assert result.code == expected
    assert not docker.owned("container", attempt=identifier)
    assert not (session_root / "runtime" / "checks" / identifier).exists()


@pytest.mark.parametrize("mode", ["timeout", "stop"])
def test_real_claude_stall(docker, image, session_root, mode):  # noqa: F811
    import threading
    from uuid import uuid4

    from aegisflow.runtime.network import NetworkPool

    from .test_controller import real_binary, start_stub

    binary = real_binary(session_root)
    name = "cli-" + uuid4().hex
    NetworkPool().create(docker, name, internal=True, labels={"role": "cli-test"})
    secret = ("fake-" + uuid4().hex).encode()
    (session_root / "token").write_bytes(secret)
    start_stub(docker, image, session_root, name, STALL="1")
    stop = Event()
    finished = Event()

    def stopper():
        while not finished.wait(0.05):
            if (session_root / "turn-two").exists():
                stop.set()
                return

    thread = threading.Thread(target=stopper)
    if mode == "stop":
        thread.start()

    @contextmanager
    def network(_):
        yield SimpleNamespace(internal=name, proxy_url=None)

    identifier = "check" + uuid4().hex
    try:
        result = ask_model(
            docker,
            session_root,
            cli="claude",
            binary=binary,
            credential="api_key",
            model="claude-sonnet-4-6",
            stop=stop,
            timeout_s=12 if mode == "timeout" else 30,  # CLI phải kịp tới lượt hai khi máy bận
            secret=secret,
            check_id=identifier,
            network=network,
            test_endpoint=endpoint_for(docker, session_root, name),
        )
    finally:
        finished.set()
        if mode == "stop":
            thread.join(5)
    assert result.code == ("timeout" if mode == "timeout" else "protocol")
    assert (session_root / "turn-two").exists()
    assert not docker.owned("container", attempt=identifier)
    assert not (session_root / "runtime" / "checks" / identifier).exists()


def test_sweep_check_interrupted_before_lock_creation(tmp_path, monkeypatch):
    from aegisflow.runtime import cli_check

    folder = tmp_path / "runtime" / "checks" / ("check" + "d" * 32)
    folder.mkdir(parents=True)
    monkeypatch.setattr(cli_check, "terminate", lambda *args: SimpleNamespace(extinction="confirmed"))
    monkeypatch.setattr(cli_check.RequestNetwork, "sweep", lambda *args: None)
    monkeypatch.setattr(cli_check, "cleanup_run", lambda *args: None)
    assert sweep_checks(Docker("test"), tmp_path) == 1
    assert not folder.exists()


def test_failed_cleanup_keeps_the_marker_for_the_sweep(harness, tmp_path, monkeypatch, caplog):
    from aegisflow.runtime import cli_check

    _, ask = harness

    def broken(*_args):
        raise OSError("private detail")

    monkeypatch.setattr(cli_check, "cleanup_run", broken)
    assert ask().code == "ok"
    folder = next((tmp_path / "runtime" / "checks").iterdir())
    assert not (folder / "token").exists()
    assert "check_cleanup_failed" in caplog.text and "private detail" not in caplog.text
    monkeypatch.setattr(cli_check, "cleanup_run", lambda *_: None)
    monkeypatch.setattr(cli_check, "terminate", lambda *_: SimpleNamespace(extinction="confirmed"))
    monkeypatch.setattr(cli_check.RequestNetwork, "sweep", lambda *_: None)
    assert sweep_checks(Docker("test"), tmp_path) == 1
    assert not folder.exists()


def test_marked_run_survives_cleanup_and_sweep(harness, tmp_path, monkeypatch):
    from aegisflow.runtime import cli_check

    _, ask = harness
    identity = "check" + "a" * 32
    run = cli_check.run_id(identity)
    account = tmp_path / "runtime" / "accounts" / ("b" * 32)
    account.mkdir(parents=True)
    (account / "login.run").write_text(run)
    assert ask().code == "ok"
    assert (tmp_path / "runtime" / run).is_dir()
    assert (tmp_path / "runtime" / "checks" / identity).is_dir()
    monkeypatch.setattr(cli_check, "terminate", lambda *args: SimpleNamespace(extinction="confirmed"))
    monkeypatch.setattr(cli_check.RequestNetwork, "sweep", lambda *args: None)
    assert cli_check.sweep_checks(Docker("test"), tmp_path) == 0
    assert (tmp_path / "runtime" / run).is_dir()
    from aegisflow.runtime.login import borrow_login

    login = json.dumps(
        {
            "auth_mode": "chatgpt",
            "OPENAI_API_KEY": None,
            "last_refresh": "2020",
            "tokens": {
                key: "fake-" + key for key in ("id_token", "access_token", "refresh_token", "account_id")
            },
        }
    )
    (account / "auth.json").write_text(login)
    home = tmp_path / "runtime" / run / "home" / "codex"
    home.mkdir(parents=True)
    (home / "auth.json").write_text(login)
    with borrow_login(tmp_path, account.name, "c" * 16, stop=lambda: False, wait_s=0, alive=lambda _: False):
        assert not (account / "login.run").exists()
    assert cli_check.sweep_checks(Docker("test"), tmp_path) == 1
    assert not (tmp_path / "runtime" / run).exists()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (b'{"models":[]}', ()),
        (b"{broken", None),
        (b"x" * (10 * 1024 * 1024), None),
        (
            json.dumps({"models": [{"slug": f"model-{i}"} for i in range(600)]}).encode(),
            tuple(f"model-{i}" for i in range(500)),
        ),
    ],
)
def test_list_output_is_bounded_and_parsed(raw, expected):
    from aegisflow.runtime.cli_check import parse_model_list

    assert parse_model_list(raw, "test-" + "credential") == expected


def test_list_output_filters_credentials_and_controls():
    from aegisflow.runtime.cli_check import parse_model_list

    secret = "test-" + "credential"
    raw = json.dumps({"models": [{"slug": "safe"}, {"slug": "x" + secret}, {"slug": "bad\nname"}]}).encode()
    assert parse_model_list(raw, secret) == ("safe",)


@pytest.mark.parametrize("case", ("empty", "broken", "oversize", "many", "credential", "control"))
def test_list_runs_codex_in_fake_box_with_bounded_output(tmp_path, monkeypatch, case):
    from aegisflow.runtime import cli_check
    from aegisflow.runtime.codex_driver import CodexDriver
    from aegisflow.runtime.login import LoginLoan

    secret = "fake-" + "credential"
    values = {
        "empty": b'{"models":[]}',
        "broken": b"{broken",
        "oversize": b"x" * (10 * 1024 * 1024),
        "many": json.dumps({"models": [{"slug": f"m-{i}"} for i in range(600)]}).encode(),
        "credential": json.dumps({"models": [{"slug": "safe"}, {"slug": "x" + secret}]}).encode(),
        "control": json.dumps({"models": [{"slug": "safe"}, {"slug": "bad\nname"}]}).encode(),
    }
    binary = BinaryIdentity(path="/fake", sha256="a" * 64, version="test")
    loan = LoginLoan(tmp_path, "fake", "chatgpt", 0, exclusive=True)
    observed = []

    @contextmanager
    def network(_):
        yield SimpleNamespace(internal="test", proxy_url=None)

    def run(docker, session, broker, **kwargs):
        observed.append((session, kwargs["loan"]))
        config = CodexDriver().session_config(session)
        assert config["argv"] == ["/opt/cli/cli", "debug", "models"]
        assert config["prompt"] == "" and config["login_file"].endswith("/auth.json")
        raw = values[case].replace(secret.encode(), b"[redacted]")
        spool = session.run_path.parent / "state" / "run.spool"
        spool.parent.mkdir(parents=True)
        writer = SpoolWriter(spool, SpoolHeader(session.attempt_id, 1, 1, "test"), max_bytes=12 * 1024 * 1024)
        for offset in range(0, len(raw), 1024 * 1024):
            writer.append("stdout", raw[offset : offset + 1024 * 1024])
        return CliOutcome(
            exit_code=0, reason="exited", extinction="confirmed", spool_path=spool, home_path=spool.parent
        )

    monkeypatch.setattr(cli_check, "run_cli", run)
    monkeypatch.setattr(cli_check, "cleanup_run", lambda *args: None)
    result = ask_model(
        Docker("test"),
        tmp_path,
        cli="codex",
        binary=binary,
        credential="chatgpt",
        model="",
        stop=Event(),
        timeout_s=1,
        loan=loan,
        network=network,
        operation="list_models",
    )
    assert observed[0][1] is loan
    assert isinstance(result, cli_check.CliModels)
    if case in ("broken", "oversize"):
        assert result.code == "list_unreadable"
    else:
        assert result.code == "ok"
        assert result.models == (
            () if case == "empty" else tuple(f"m-{i}" for i in range(500)) if case == "many" else ("safe",)
        )


def test_list_output_rejects_unexpected_model_structure():
    from aegisflow.runtime.cli_check import parse_model_list

    assert parse_model_list(b'{"models":[{"id":"unknown"}]}') is None


def test_codex_check_requires_a_model_answer(tmp_path):
    from aegisflow.runtime.cli_check import _classify
    from aegisflow.runtime.codex_driver import CodexDriver

    spool = tmp_path / "spool"
    writer = SpoolWriter(spool, SpoolHeader("check", 1, 1, "test"), max_bytes=10000)
    writer.append("stdout", b'{"type":"thread.started"}\n')
    outcome = CliOutcome(
        exit_code=0, reason="exited", extinction="confirmed", spool_path=spool, home_path=tmp_path
    )
    assert _classify(outcome, CodexDriver(), "codex").code == "protocol"
