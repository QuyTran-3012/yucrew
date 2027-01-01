import hashlib
import json
import multiprocessing
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path
from uuid import uuid4

import pytest

from aegisflow.runtime.broker import Broker, BrokerScope
from aegisflow.runtime.controller import CliSession, cleanup_run
from aegisflow.runtime.controller import TestEndpoint as Endpoint
from aegisflow.runtime.controller import run_cli as controller_run_cli
from aegisflow.runtime.docker import Docker, DockerError
from aegisflow.runtime.network import NetworkPool
from aegisflow.runtime.process import find, terminate
from aegisflow.runtime.profiles import BinaryIdentity, ProfileRejected
from aegisflow.runtime.provider_egress import Trust
from aegisflow.runtime.spool import replay

from .test_process import assert_network_blocked, sandbox_for


@pytest.fixture
def session_root():
    root = Path(tempfile.mkdtemp(prefix=".cli-", dir=Path.cwd()))
    try:
        yield root
    finally:
        shutil.rmtree(root)


def endpoint_for(docker, root, network, *, origin="https://model:8443"):
    addresses = []
    for identifier in docker.owned("container", role="stub"):
        info = json.loads(docker.run("inspect", identifier).stdout)[0]
        net = info["NetworkSettings"]["Networks"].get(network)
        if net:
            addresses.append(net["IPAddress"])
    return Endpoint(origin=origin, trust=Trust(tuple(addresses), str(root / "ca.pem")), network=network)


def run_cli(docker, session, broker, **kwargs):
    endpoint = None
    if session.relay_url:
        if session.credential == "api_key":
            from urllib.parse import urlsplit

            host = urlsplit(session.relay_url).hostname
            endpoint = endpoint_for(
                docker, session.token_path.parent, session.network, origin=f"https://{host}:8443"
            )
        else:
            endpoint = Endpoint(origin=session.relay_url, trust=Trust(), network=session.network)
    return controller_run_cli(docker, session, broker, test_endpoint=endpoint, **kwargs)


TLS_STUB = r"""
import ssl
original_post = Handler.do_POST

def audited_post(self):
    expected_file = Path('/out/expected-key')
    if not expected_file.exists():
        expected_file = Path('/out/token')
    expected = expected_file.read_text().strip() if expected_file.exists() else None
    received = self.headers.get('x-api-key') or self.headers.get('authorization', '').removeprefix('Bearer ')
    with Path('/out/endpoint.jsonl').open('a') as file:
        file.write(json.dumps({
            'path': self.path, 'method': 'POST',
            'authorized': expected is not None and received == expected,
            'header': 'x-api-key' if self.headers.get('x-api-key') else 'authorization',
        }) + '\n')
    redirect_file = Path('/out/redirect')
    redirect = redirect_file.read_text() if redirect_file.exists() else os.environ.get('REDIRECT')
    if redirect:
        self.rfile.read(int(self.headers.get('Content-Length', '0')))
        self.send_response(307)
        self.send_header('Location', redirect)
        self.send_header('Content-Length', '0')
        self.end_headers()
        return
    original_post(self)

Handler.do_POST = audited_post
if 'Listener' in globals():
    listener = ThreadingHTTPServer(('0.0.0.0', 8081), Listener)
    threading.Thread(target=listener.serve_forever, daemon=True).start()
plain = ThreadingHTTPServer(('0.0.0.0', 8080), Handler)
threading.Thread(target=plain.serve_forever, daemon=True).start()
server = ThreadingHTTPServer(('0.0.0.0', 8443), Handler)
context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.load_cert_chain('/out/ca.pem', '/out/tls-key.pem')
server.socket = context.wrap_socket(server.socket, server_side=True)
print('ready', flush=True)
server.serve_forever()
"""


def make_session(root, binary, **changes):
    token = root / "token"
    token.write_text("fake-" + uuid4().hex)
    token.chmod(0o600)
    values = dict(
        credential="api_key",
        attempt_id=uuid4().hex,
        request_id=uuid4().hex,
        generation=1,
        policy_epoch=1,
        binary=binary,
        tools=("mcp__broker__read_file", "mcp__broker__run_command"),
        prompt="prompt-" + uuid4().hex,
        model="claude-sonnet-4-6",
        relay_url=None,
        proxy_url="http://127.0.0.1:9",
        network="none",
        token_path=token,
        data_dir=root,
        timeout_s=60,
    )
    if changes.get("relay_url") or changes.get("cli") == "codex":
        values["credential"] = "api_key"
    values.update(changes)
    return CliSession.model_validate(values)


def broker_for(session, sandbox):
    return Broker(
        sandbox,
        socket_path=os.path.relpath(session.run_path / "broker.sock"),
        scope=BrokerScope(session.attempt_id, session.generation, session.policy_epoch),
        allow_write=False,
        commands=None,
        rebind=lambda _: pytest.fail("unexpected_rebind"),
        epoch_now=lambda: 1,
        on_receipt=lambda *_: None,
    )


def test_binary_changed_refused_without_create(docker, image, session_root, monkeypatch):
    binary = session_root / "binary"
    binary.write_bytes(b"old")
    binary.chmod(0o700)
    identity = BinaryIdentity(path=str(binary), sha256=hashlib.sha256(b"old").hexdigest(), version="test")
    from aegisflow.runtime.login import borrow_login
    from tests.runtime.test_claude_login import credentials

    account = uuid4().hex
    credentials(session_root / "runtime/accounts" / account / "login")
    session = make_session(session_root, identity, credential="claude_login", token_path=None)
    binary.write_bytes(b"new")
    broker = broker_for(session, sandbox_for(docker, image, session))
    original, creates = docker.run, []

    def run(*args, **kwargs):
        if args[0] == "create":
            creates.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(docker, "run", run)
    with (
        borrow_login(
            session_root,
            account,
            session.run_path.parent.name,
            kind="claude_login",
            stop=lambda: False,
            wait_s=0,
            alive=lambda _: False,
        ) as loan,
        pytest.raises(ProfileRejected, match="^binary_changed$"),
    ):
        run_cli(
            docker,
            session,
            broker,
            stop=threading.Event(),
            on_started=lambda *_: pytest.fail("created"),
            loan=loan,
        )
    assert find(docker, session.attempt_id) == ()
    assert creates == []


def real_binary(root):
    path = os.environ.get("YUCREW_CONFORMANCE_CLI") or shutil.which("claude")
    if path is None:
        pytest.skip("Không có binary claude")
    resolved = root / "cli"
    shutil.copyfile(Path(path).resolve(), resolved)
    resolved.chmod(0o700)
    return BinaryIdentity(
        path=str(resolved), sha256=hashlib.sha256(resolved.read_bytes()).hexdigest(), version="test"
    )


def start_stub(
    docker, image, root, network, *, script_name="stub_model.py", alias="model", source=None, **env
):
    from .test_provider_egress import certificate_files

    ca = root / "ca.pem"
    if not ca.exists() or alias != "model":
        certificate_files(root, hostname=alias)
    script = root / "stub.py"
    source = (source or Path(__file__).with_name(script_name).read_text()).split(
        'if __name__ == "__main__":'
    )[0]
    script.write_text(source + TLS_STUB)
    identifier = (
        docker.run(
            "run",
            "--pull",
            "never",
            "-d",
            *docker.labels(role="stub"),
            "--network",
            network,
            "--network-alias",
            alias,
            *(part for key, value in env.items() for part in ("-e", f"{key}={value}")),
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            "--mount",
            f"type=bind,src={script},dst=/stub.py,readonly",
            "--mount",
            f"type=bind,src={root},dst=/out",
            image,
            "python",
            "-I",
            "/stub.py",
        )
        .stdout.decode()
        .strip()
    )
    deadline = time.monotonic() + 5
    while b"ready" not in docker.run("logs", identifier).stdout:
        assert time.monotonic() < deadline, "stub_not_ready"
        time.sleep(0.02)
    return identifier


@pytest.fixture
def cli_case(docker, image, session_root, request):
    binary = real_binary(session_root)
    network = "cli-" + uuid4().hex
    NetworkPool().create(docker, network, internal=True, labels={"role": "cli-test"})
    session = make_session(session_root, binary, network=network, relay_url="http://model:8080")
    sandbox = sandbox_for(docker, image, session)
    assert sandbox.write_file("input.txt", "hello").exit_code == 0
    model = start_stub(
        docker, image, session_root, network, STALL="1" if getattr(request, "param", False) else "0"
    )
    broker = broker_for(session, sandbox)
    receipts = []
    broker.on_receipt = lambda receipt, _: receipts.append(receipt)
    return session, broker, model, receipts


def test_real_cli_broker_result_and_extinction(docker, cli_case, monkeypatch):
    session, broker, model, receipts = cli_case
    started = []
    # Chậm hơn hạn 3 giây mà bản thử K00 từng đặt cho mỗi lần gọi công cụ.
    sandbox, run = broker.sandbox, broker.sandbox.run

    def slow(*args, **kwargs):
        if args[0][0] != "cat":
            time.sleep(4)
        return run(*args, **kwargs)

    monkeypatch.setattr(sandbox, "run", slow)

    def record(identifier, started_at):
        state = json.loads(docker.run("inspect", "--format", "{{json .State}}", identifier).stdout)
        assert not state["Running"]
        started.append((identifier, started_at))

    outcome = run_cli(docker, session, broker, stop=threading.Event(), on_started=record)
    assert len(started) == 1
    assert outcome.exit_code == 0 and outcome.extinction == "confirmed"
    frames = replay(outcome.spool_path, 0).frames
    records = [json.loads(f.payload) for f in frames if f.kind == "stdout"]
    assert any(row.get("type") == "result" and not row.get("is_error") for row in records)
    assert find(docker, session.attempt_id) == ()
    requests = [json.loads(line) for line in (session.data_dir / "requests.jsonl").read_text().splitlines()]
    assert len(requests) >= 3
    assert all(all(name.startswith("mcp__broker__") for name in row["tools"]) for row in requests)
    assert [row["turn"] for row in requests if row["main"]] == [0, 1, 2]
    observed = outcome.spool_path.read_bytes() + docker.run("logs", model).stdout
    assert all(
        value not in observed
        for value in (
            session.prompt.encode(),
            session.token_path.read_bytes(),
            broker.token.encode(),
        )
    )
    assert [(r.kind, r.exit_code) for r in receipts] == [("file_read", 0), ("command", 0)]
    assert outcome.home_path.is_dir()
    assert any(outcome.home_path.rglob("*.jsonl"))
    assert (session.run_path / "session.json").stat().st_mode & 0o777 == 0o600
    for directory in (session.run_path, outcome.home_path, outcome.spool_path.parent):
        assert directory.stat().st_mode & 0o777 == 0o700


def wait_turn(session):
    deadline = time.monotonic() + 45  # chỉ là chờ CLI khởi động
    while not (session.data_dir / "turn-two").exists():
        assert time.monotonic() < deadline, "turn_two_not_reached"
        time.sleep(0.02)


@pytest.mark.parametrize("cli_case", [True], indirect=True)
def test_short_docker_silence_does_not_end_the_run(docker, cli_case, monkeypatch):
    session, broker, _, _ = cli_case
    stop, result, failures = threading.Event(), [], []
    original = docker.run

    def flaky(*args, **kwargs):
        if args[:3] == ("inspect", "--format", "{{json .State}}") and len(failures) < 5:
            failures.append(args)
            raise DockerError("docker_timeout")
        return original(*args, **kwargs)

    monkeypatch.setattr(docker, "run", flaky)

    def run():
        result.append(run_cli(docker, session, broker, stop=stop, on_started=lambda *_: None))

    thread = threading.Thread(target=run)
    thread.start()
    try:
        wait_turn(session)
        assert len(failures) == 5 and thread.is_alive()
    finally:
        stop.set()
        thread.join(20)
    assert result[0].reason == "stopped" and result[0].extinction == "confirmed"


@pytest.mark.parametrize("cli_case", [True], indirect=True)
def test_stop_turn_two_and_canaries(docker, cli_case):
    session, broker, _, _ = cli_case
    stop = threading.Event()
    result, recorded = [], []
    thread = threading.Thread(
        target=lambda: result.append(
            run_cli(
                docker, session, broker, stop=stop, on_started=lambda *identity: recorded.append(identity)
            )
        )
    )
    thread.start()
    try:
        wait_turn(session)
        identifier = recorded[0][0]
        observed = docker.run("inspect", identifier).stdout + docker.run("logs", identifier).stdout
        assert all(
            value not in observed
            for value in (session.prompt.encode(), session.token_path.read_bytes(), broker.token.encode())
        )
        assert_network_blocked(docker, session, identifier)
        stop.set()
        thread.join(5)
        assert not thread.is_alive()
        outcome = result[0]
        assert outcome.reason == "stopped" and outcome.extinction == "confirmed"
        assert find(docker, session.attempt_id) == ()
        assert all(
            value not in outcome.spool_path.read_bytes()
            for value in (session.prompt.encode(), session.token_path.read_bytes(), broker.token.encode())
        )
    finally:
        stop.set()
        thread.join(6)


def worker_run(install_id, session, broker):
    run_cli(Docker(install_id), session, broker, stop=threading.Event(), on_started=lambda *_: None)


def recover_run(install_id, attempt, spool, pipe):
    docker = Docker(install_id)
    found = find(docker, attempt)
    receipt = terminate(docker, attempt, 20)
    if receipt.extinction == "confirmed":
        cleanup_run(docker, attempt, spool.parents[3])
    first, second = replay(spool, 0), replay(spool, 0)
    pipe.send((len(found), receipt.extinction, len(first.frames), first == second))
    pipe.close()


@pytest.mark.parametrize("cli_case", [True], indirect=True)
def test_killed_worker_recovered_in_new_process_and_replayed(docker, cli_case):
    session, broker, _, _ = cli_case
    context = multiprocessing.get_context("fork")
    worker = context.Process(target=worker_run, args=(docker.install_id, session, broker))
    worker.start()
    try:
        wait_turn(session)
        worker.kill()
        worker.join(3)
        assert worker.exitcode == -9
        parent, child = context.Pipe(duplex=False)
        recovery = context.Process(
            target=recover_run,
            args=(docker.install_id, session.attempt_id, session.run_path.parent / "state/run.spool", child),
        )
        recovery.start()
        try:
            assert parent.poll(30), "recovery_timeout"
            found, extinction, count, equal = parent.recv()
            assert found == 2 and extinction == "confirmed" and count > 2 and equal
            recovery.join(2)
            assert recovery.exitcode == 0
        finally:
            if recovery.is_alive():
                recovery.kill()
                recovery.join(2)
            parent.close()
            child.close()
        assert find(docker, session.attempt_id) == ()
        assert not docker.owned("container", request=session.request_id, role="relay")
        assert not (session.run_path / "run-token").exists()
    finally:
        if worker.is_alive():
            worker.kill()
            worker.join(2)
        terminate(docker, session.attempt_id, 20)


def test_callback_failure_is_sanitized_and_terminates(docker, cli_case):
    session, broker, _, _ = cli_case
    canary = session.prompt + broker.token

    def crash(*_):
        raise RuntimeError(canary)

    outcome = run_cli(docker, session, broker, stop=threading.Event(), on_started=crash)
    assert outcome.reason == "controller_failed" and outcome.extinction == "confirmed"
    assert canary not in str(outcome)
    assert find(docker, session.attempt_id) == ()


def test_driver_session_config_and_files(tmp_path):
    from aegisflow.runtime.driver import driver_for

    binary = BinaryIdentity(path="/bin/cli", sha256="a" * 64, version="1")
    session = make_session(
        tmp_path, binary, attempt_id="attempt", request_id="request", prompt="hello", model="model"
    )
    driver = driver_for("claude")
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": "/home/agent",
        "CLAUDE_CONFIG_DIR": "/home/agent/config",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "CLAUDE_CODE_MAX_RETRIES": "3",
        "DISABLE_AUTOUPDATER": "1",
        "DISABLE_TELEMETRY": "1",
        "DISABLE_ERROR_REPORTING": "1",
        "ENABLE_TOOL_SEARCH": "false",
        "MCP_TIMEOUT": "30000",
        "MCP_TOOL_TIMEOUT": "660000",
        "NO_PROXY": "127.0.0.1",
        "no_proxy": "127.0.0.1",
        "HTTP_PROXY": "http://127.0.0.1:9",
        "HTTPS_PROXY": "http://127.0.0.1:9",
        "ALL_PROXY": "http://127.0.0.1:9",
        "http_proxy": "http://127.0.0.1:9",
        "https_proxy": "http://127.0.0.1:9",
        "all_proxy": "http://127.0.0.1:9",
    }
    expected = {
        "argv": [
            "/opt/cli/cli",
            "-p",
            "--output-format",
            "stream-json",
            "--verbose",
            "--tools",
            "",
            "--strict-mcp-config",
            "--mcp-config",
            "/run/aegis/mcp.json",
            "--allowedTools",
            "mcp__broker__*",
            "--setting-sources",
            "",
            "--model",
            "model",
        ],
        "env": env,
        "cwd": "/home/agent",
        "prompt": "hello",
        "secret_env": "ANTHROPIC_API_KEY",
        "expected_tools": ("mcp__broker__read_file", "mcp__broker__run_command"),
        "tool_check": "claude_init",
        "relay_port": 9988,
        "timeout_s": 60,
        "grace_s": 2,
        "max_bytes": 16777216,
        "header": {
            "attempt_id": "attempt",
            "generation": 1,
            "policy_epoch": 1,
            "controller_id": "c7ce66d0fb14e3c2",
        },
    }
    assert driver.session_config(session) == expected
    assert driver.files(session, "token") == {
        "mcp.json": {
            "mcpServers": {
                "broker": {
                    "type": "http",
                    "url": "http://127.0.0.1:9988/mcp",
                    "headers": {"Authorization": "Bearer token"},
                }
            }
        }
    }
    env = dict(
        env,
        ANTHROPIC_BASE_URL="http://model.local:123",
        NO_PROXY="127.0.0.1,model.local",
        no_proxy="127.0.0.1,model.local",
    )
    assert driver.session_config(
        session.model_copy(update={"relay_url": "http://model.local:123", "credential": "api_key"})
    ) == dict(expected, env=env, secret_env="ANTHROPIC_API_KEY")


def test_unknown_driver_rejected():
    from aegisflow.runtime.driver import driver_for

    with pytest.raises(ValueError, match="unknown_cli"):
        driver_for("unknown")


@pytest.mark.parametrize(
    ("cli", "credential", "has_token", "has_loan"),
    [
        ("codex", "api_key", False, False),
        ("codex", "chatgpt", True, True),
        ("claude", "chatgpt", False, True),
        ("codex", "chatgpt", False, False),
        ("codex", "api_key", True, True),
    ],
)
def test_invalid_credential_refused_before_creation(tmp_path, cli, credential, has_token, has_loan):
    from typing import Any, cast

    identity = BinaryIdentity(path="/fake", sha256="a" * 64, version="test")
    session = make_session(
        tmp_path,
        identity,
        cli=cli,
        credential=credential,
        token_path=tmp_path / "token" if has_token else None,
    )
    with pytest.raises(ProfileRejected, match="credential_invalid"):
        run_cli(
            cast(Any, None),
            session,
            cast(Any, None),
            stop=threading.Event(),
            on_started=lambda *_: pytest.fail("created"),
            loan=cast(Any, object()) if has_loan else None,
        )
    assert not session.run_path.exists()


def test_login_unknown_extinction_recovers(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from typing import Any, cast

    import aegisflow.runtime.controller as controller_module
    from aegisflow.runtime.login import borrow_login
    from aegisflow.runtime.process import ExtinctionReceipt

    from .test_login import payload

    account = "a" * 32
    folder = tmp_path / "runtime" / "accounts" / account
    folder.mkdir(parents=True)
    (folder / "auth.json").write_bytes(payload())
    binary = BinaryIdentity(path="/fake", sha256="a" * 64, version="test")
    session = make_session(tmp_path, binary, cli="codex", credential="chatgpt", token_path=None)
    run_id = session.run_path.parent.name
    broker = SimpleNamespace(
        scope=SimpleNamespace(attempt_id=session.attempt_id, generation=1, policy_epoch=1),
        offered_tools=tuple(sorted(session.tools)),
        socket_path=str(session.run_path / "broker.sock"),
        stop=lambda: None,
    )

    def fail_image(_docker):
        (folder / "login/auth.json").write_bytes(payload(token="refreshed"))
        raise DockerError("docker_failed")

    monkeypatch.setattr(controller_module, "ensure_control_image", fail_image)
    monkeypatch.setattr(
        controller_module,
        "terminate",
        lambda *_: ExtinctionReceipt(extinction="unknown", survivors=0, exit_code=None),
    )
    with borrow_login(tmp_path, account, run_id, stop=lambda: False, wait_s=1, alive=lambda _: False) as loan:
        outcome = run_cli(
            cast(Any, None),
            session,
            cast(Any, broker),
            stop=threading.Event(),
            on_started=lambda *_: None,
            loan=loan,
        )
    assert outcome.extinction == "unknown"
    assert (folder / "login/auth.json").read_bytes() == payload(token="refreshed")
    assert (folder / "login.runs" / session.run_path.parent.name).exists()
    with borrow_login(tmp_path, account, "b" * 16, stop=lambda: False, wait_s=1, alive=lambda _: False):
        assert (folder / "login/auth.json").read_bytes() == payload(token="refreshed")
    assert not (folder / "login.runs" / session.run_path.parent.name).exists()


def test_login_return_oserror_keeps_outcome_and_marker(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from typing import Any, cast

    import aegisflow.runtime.controller as controller_module
    from aegisflow.runtime.login import LoginLoan, borrow_login
    from aegisflow.runtime.process import ExtinctionReceipt

    from .test_login import payload

    account = "a" * 32
    folder = tmp_path / "runtime/accounts" / account
    folder.mkdir(parents=True)
    (folder / "auth.json").write_bytes(payload())
    binary = BinaryIdentity(path="/fake", sha256="a" * 64, version="test")
    session = make_session(tmp_path, binary, cli="codex", credential="chatgpt", token_path=None)
    broker = SimpleNamespace(
        scope=SimpleNamespace(attempt_id=session.attempt_id, generation=1, policy_epoch=1),
        offered_tools=tuple(sorted(session.tools)),
        socket_path=str(session.run_path / "broker.sock"),
        stop=lambda: None,
    )

    def fail_image(_docker):
        raise DockerError("docker_failed")

    def fail_return(_self):
        raise OSError("failure")

    monkeypatch.setattr(controller_module, "ensure_control_image", fail_image)
    monkeypatch.setattr(
        controller_module,
        "terminate",
        lambda *_: ExtinctionReceipt(extinction="confirmed", survivors=0, exit_code=None),
    )
    monkeypatch.setattr(LoginLoan, "finished", fail_return)
    with borrow_login(
        tmp_path, account, session.run_path.parent.name, stop=lambda: False, wait_s=1, alive=lambda _: False
    ) as borrowed:
        outcome = run_cli(
            cast(Any, None),
            session,
            cast(Any, broker),
            stop=threading.Event(),
            on_started=lambda *_: None,
            loan=borrowed,
        )
    assert outcome.reason == "docker_failed" and outcome.extinction == "confirmed"
    assert (folder / "login.runs" / session.run_path.parent.name).exists()
    assert (folder / "login/auth.json").read_bytes() == payload()


def check_relay_boundary(docker, session, broker, execute):
    key = session.token_path.read_bytes()
    result, started = [], []
    stop = threading.Event()
    thread = threading.Thread(
        target=lambda: result.append(execute(stop, lambda identifier, _: started.append(identifier)))
    )
    thread.start()
    try:
        deadline = time.monotonic() + 45
        while not started:
            assert thread.is_alive() and time.monotonic() < deadline
            time.sleep(0.02)
        identifier = started[0]
        inspection = docker.run("inspect", identifier).stdout
        assert inspection
        info = json.loads(inspection)[0]
        isolated = all(m["Source"] != str(session.token_path) for m in info["Mounts"])
        assert isolated
        token_mount = next(m for m in info["Mounts"] if m["Destination"] == "/run/secret/token")
        assert token_mount["Source"] == str(session.run_path / "run-token")
        assert not token_mount["RW"]
        assert Path(token_mount["Source"]).stat().st_mode & 0o777 == 0o600
        wait_turn(session)
        assert thread.is_alive()
        relay = docker.owned("container", request=session.request_id, role="relay")
        assert len(relay) == 1
        assert not docker.owned("container", request=session.request_id, role="proxy")
        relay_info = json.loads(docker.run("inspect", relay[0]).stdout)[0]
        assert any(
            m["Source"] == str(session.token_path) and m["Destination"] == "/run/provider-key"
            for m in relay_info["Mounts"]
        )
        config = json.loads(relay_info["Config"]["Cmd"][-1])
        path = config["paths"][0][1]
        url = "http://" + relay_info["Name"].lstrip("/") + ":3128"
        egress = next(name for name in relay_info["NetworkSettings"]["Networks"] if name.endswith("-egress"))
        target_id = (
            docker.run(
                "run",
                "--pull",
                "never",
                "-d",
                *docker.labels(role="direct-probe"),
                "--network",
                egress,
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--user",
                f"{os.getuid()}:{os.getgid()}",
                "--entrypoint",
                "python",
                info["Image"],
                "-c",
                "import socket,time; s=socket.create_server(('0.0.0.0',8443)); time.sleep(60)",
            )
            .stdout.decode()
            .strip()
        )
        target = json.loads(docker.run("inspect", target_id).stdout)[0]["NetworkSettings"]["Networks"][
            egress
        ]["IPAddress"]
        docker.run(
            "exec",
            target_id,
            "python",
            "-c",
            "import socket,time\nfor _ in range(100):\n"
            " try: socket.create_connection(('127.0.0.1',8443),.1).close(); break\n"
            " except OSError: time.sleep(.02)\nelse: raise SystemExit(1)",
        )
        before = len((session.data_dir / "endpoint.jsonl").read_text().splitlines())
        try:
            probe = docker.run("exec", identifier, "python", "-c", BOUNDARY_PROBE, url, path, target).stdout
        finally:
            docker.run("rm", "-f", target_id)
        assert probe
        assert json.loads(probe) == [403, False]
        assert len((session.data_dir / "endpoint.jsonl").read_text().splitlines()) == before
        environment = docker.run("exec", identifier, "python", "-c", ENVIRONMENT_PROBE).stdout
        relay_logs = docker.run("logs", relay[0]).stdout
        assert environment and relay_logs
        captured = inspection + environment + relay_logs + docker.run("logs", identifier).stdout
        hidden = key not in captured
        assert hidden
        (session.data_dir / "release").touch()
        thread.join(30)
        assert not thread.is_alive() and result
        outcome = result[0]
        assert outcome.exit_code == 0 and outcome.extinction == "confirmed"
        records = [
            json.loads(line) for line in (session.data_dir / "endpoint.jsonl").read_text().splitlines()
        ]
        assert records and all(row["authorized"] for row in records)
        assert {(row["method"], row["path"]) for row in records} == {("POST", path)}
        outputs = [outcome.spool_path.read_bytes()]
        for root in (session.run_path, outcome.home_path):
            outputs.extend(
                p.read_bytes()
                for p in root.rglob("*")
                if p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(root.resolve())
            )
        assert outputs[0] and any(outputs[1:])
        hidden = all(key not in value for value in outputs)
        assert hidden
        assert not (session.run_path / "run-token").exists()
        assert not docker.owned("container", request=session.request_id, role="relay")
    finally:
        (session.data_dir / "release").touch()
        stop.set()
        thread.join(30)


BOUNDARY_PROBE = """
import http.client,json,socket,sys,os
from urllib.parse import urlsplit
for name in tuple(os.environ):
 if 'proxy' in name.lower(): del os.environ[name]
u=urlsplit(sys.argv[1])
c=http.client.HTTPConnection(u.hostname,u.port,timeout=3)
c.request('POST',sys.argv[2],b'{}',{'Authorization':'Bearer '+'wrong-'+'x'*40})
r=c.getresponse()
status=r.status
r.read()
c.close()
try:
 s=socket.create_connection((sys.argv[3],8443),1)
 s.close()
 direct=True
except OSError: direct=False
print(json.dumps([status,direct]))
"""
ENVIRONMENT_PROBE = """
from pathlib import Path
import sys
for path in Path('/proc').glob('[0-9]*/environ'):
 try: sys.stdout.buffer.write(path.read_bytes())
 except OSError: pass
"""


@pytest.mark.parametrize("cli_case", [True], indirect=True)
def test_api_key_relay_hides_key_and_removes_token(docker, image, cli_case):
    session, broker, *_ = cli_case
    check_relay_boundary(
        docker,
        session,
        broker,
        lambda stop, started: run_cli(
            docker,
            session,
            broker,
            stop=stop,
            on_started=started,
        ),
    )


def test_redirect_fails_without_forwarding_key(docker, cli_case):
    session, broker, *_ = cli_case
    (session.data_dir / "redirect").write_text("https://model:8443/second-address")
    outcome = run_cli(docker, session, broker, stop=threading.Event(), on_started=lambda *_: None)
    assert outcome.exit_code != 0
    records = [json.loads(line) for line in (session.data_dir / "endpoint.jsonl").read_text().splitlines()]
    assert records and all(row["authorized"] for row in records)
    assert all(row["path"] != "/second-address" for row in records)
    assert not docker.owned("container", request=session.request_id, role="relay")
    assert not (session.run_path / "run-token").exists()


def test_api_key_uses_secret_relay(docker, cli_case):
    original, broker, *_ = cli_case
    session = original.model_copy(update={"credential": "api_key"})
    captured = []
    outcome = run_cli(
        docker,
        session,
        broker,
        stop=threading.Event(),
        on_started=lambda *_: captured.extend(
            docker.run("inspect", identifier).stdout
            for identifier in docker.owned("container", request=session.request_id, role="relay")
        ),
    )
    assert outcome.exit_code == 0 and outcome.extinction == "confirmed"
    assert captured and captured[0]
    mounts = json.loads(captured[0])[0]["Mounts"]
    assert any(
        m["Source"] == str(session.token_path) and m["Destination"] == "/run/provider-key" for m in mounts
    )
    assert not docker.owned("container", request=session.request_id, role="relay")


def test_plain_model_url_is_not_a_session_setting(session_root):
    from pydantic import ValidationError

    binary = BinaryIdentity(path="/fake", sha256="a" * 64, version="test")
    with pytest.raises(ValidationError) as caught:
        make_session(session_root, binary, model_url="http://model:8080")
    assert caught.value.errors()[0]["type"] == "extra_forbidden"


@pytest.mark.parametrize(
    ("prefix", "wire"),
    [("/gateway/v1", "/gateway/v1/messages?beta=true"), ("/gateway", "/gateway/v1/messages?beta=true")],
)
def test_claude_custom_path_and_default_bearer(docker, cli_case, prefix, wire):
    original, broker, *_ = cli_case
    session = original.model_copy(update={"provider_origin": "https://model:8443", "api_path": prefix})
    outcome = run_cli(docker, session, broker, stop=threading.Event(), on_started=lambda *_: None)
    assert outcome.exit_code == 0
    records = [json.loads(line) for line in (session.data_dir / "endpoint.jsonl").read_text().splitlines()]
    assert records and all(row["authorized"] for row in records)
    assert {(row["path"], row["header"]) for row in records} == {(wire, "authorization")}


@pytest.mark.parametrize("location", ["run/provider-key", "state/provider-key", "home/provider-key"])
def test_key_inside_controller_mount_refused_before_create(docker, cli_case, monkeypatch, location):
    original, broker, *_ = cli_case
    target = original.run_path.parent / location
    target.parent.mkdir(parents=True, exist_ok=True)
    key = original.token_path.read_bytes()
    target.write_bytes(key)
    target.chmod(0o600)
    session = original.model_copy(update={"token_path": target})
    creates = []
    original_run = docker.run

    def recorded(*args, **kwargs):
        if args[0] == "create":
            creates.append(True)
        return original_run(*args, **kwargs)

    endpoint = endpoint_for(docker, original.token_path.parent, original.network)
    monkeypatch.setattr(docker, "run", recorded)
    with pytest.raises(ProfileRejected, match="^credential_invalid$"):
        controller_run_cli(
            docker,
            session,
            broker,
            stop=threading.Event(),
            on_started=lambda *_: None,
            test_endpoint=endpoint,
        )
    assert creates == []
    intact = target.read_bytes() == key
    assert intact


def check_private_endpoint_denied(docker, session, broker, monkeypatch):
    captured, relays = [], []
    original_run = docker.run

    def recorded(*args, **kwargs):
        if args[0] == "rm" and args[-1] in relays:
            captured.append(original_run("logs", args[-1]).stdout)
        return original_run(*args, **kwargs)

    def started(*_):
        relays.extend(docker.owned("container", attempt=session.attempt_id, role="relay"))

    endpoint = Endpoint(
        origin="https://model:8443",
        trust=Trust((), str(session.token_path.parent / "ca.pem")),
        network=session.network,
    )
    monkeypatch.setattr(docker, "run", recorded)
    outcome = controller_run_cli(
        docker, session, broker, stop=threading.Event(), on_started=started, test_endpoint=endpoint
    )
    assert outcome.exit_code != 0 and outcome.extinction == "confirmed"
    assert captured and all(captured)
    metadata = [json.loads(line) for output in captured for line in output.splitlines()]
    assert any(row["status"] == "address_refused" for row in metadata)
    hidden = all(session.token_path.read_bytes() not in value for value in captured)
    assert hidden
    assert not (session.data_dir / "endpoint.jsonl").exists()


def test_claude_private_endpoint_without_explicit_trust_sends_no_key(docker, cli_case, monkeypatch):
    session, broker, *_ = cli_case
    check_private_endpoint_denied(docker, session, broker, monkeypatch)
