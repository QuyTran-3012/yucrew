"""Kiểm tra đăng nhập Codex thật với model giả."""

import base64
import hashlib
import json
import os
import threading
import time
from uuid import uuid4

import pytest

import aegisflow.runtime.controller as controller
from aegisflow.runtime.broker import Broker, BrokerScope
from aegisflow.runtime.login import borrow_login, codex_login_path
from aegisflow.runtime.process import ExtinctionReceipt, find
from aegisflow.runtime.submit import OutputBox
from aegisflow.usage.parser import codex_usage

from .test_codex_run import codex_case, execute, stdout  # noqa: F401
from .test_controller import run_cli, session_root  # noqa: F401
from .test_process import sandbox_for

pytestmark = pytest.mark.parametrize("codex_case", ["chatgpt"], indirect=True)
ACCOUNT = "a" * 32
OLD = "made-up-" + "refresh-old"
NEW = "made-up-" + "refresh-1"


def jwt(exp):
    def part(value):
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

    return (
        part({"alg": "none"})
        + "."
        + part(
            {
                "exp": exp,
                "email": "fake@localhost",
                "https://api.openai.com/auth": {
                    "chatgpt_plan_type": "plus",
                    "chatgpt_account_id": "acct-fake",
                    "chatgpt_user_id": "u",
                },
            }
        )
        + ".c2ln"
    )


def setup_login(session):
    folder = session.data_dir / "runtime/accounts" / ACCOUNT
    folder.mkdir(parents=True)
    token = jwt(int(time.time()) - 3600)
    data = {
        "auth_mode": "chatgpt",
        "OPENAI_API_KEY": None,
        "tokens": {"id_token": token, "access_token": token, "refresh_token": OLD, "account_id": "acct-fake"},
        "last_refresh": "2020-01-01T00:00:00Z",
    }
    (folder / "auth.json").write_text(json.dumps(data))
    return folder


def loan(session):
    return borrow_login(
        session.data_dir,
        ACCOUNT,
        session.run_path.parent.name,
        stop=lambda: False,
        wait_s=1,
        alive=lambda _: False,
    )


def records(path):
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_expired_login_is_refreshed_once_and_kept(docker, image, codex_case):  # noqa: F811
    session = codex_case[0]
    folder = setup_login(session)
    with loan(session) as borrowed:
        outcome = execute(docker, image, codex_case, [{"text": "done"}], loan=borrowed)
    assert outcome.exit_code == 0
    assert codex_usage(f"codex/{session.binary.version}", stdout(outcome)).complete
    matched = records(session.data_dir / "refreshes.jsonl") == [OLD]
    assert matched
    matched = json.loads(codex_login_path(folder).read_text())["tokens"]["refresh_token"] == NEW
    assert matched
    assert (outcome.home_path / "codex/auth.json").is_symlink()
    assert not (folder / "login.runs" / session.run_path.parent.name).exists()


def test_next_run_uses_the_refreshed_login(docker, image, codex_case):  # noqa: F811
    session, _, _ = codex_case
    folder = setup_login(session)
    with loan(session) as borrowed:
        first = execute(docker, image, codex_case, [{"text": "done"}], loan=borrowed)
    assert first.exit_code == 0
    token = json.loads(codex_login_path(folder).read_text())["tokens"]["access_token"]
    second = session.model_copy(update={"attempt_id": uuid4().hex})
    sandbox = sandbox_for(docker, image, second)
    broker = Broker(
        sandbox,
        socket_path=os.path.relpath(second.run_path / "broker.sock"),
        scope=BrokerScope(second.attempt_id, second.generation, second.policy_epoch),
        allow_write=False,
        commands=None,
        rebind=lambda _: pytest.fail("rebind"),
        epoch_now=lambda: 1,
        on_receipt=lambda *_: None,
        outputs=OutputBox(frozenset({"requirements"})),
    )
    with loan(second) as borrowed:
        outcome = run_cli(
            docker, second, broker, stop=threading.Event(), on_started=lambda *_: None, loan=borrowed
        )
    assert outcome.exit_code == 0
    matched = records(session.data_dir / "refreshes.jsonl") == [OLD]
    assert matched
    requests = records(session.data_dir / "requests.jsonl")
    assert len(requests) == 2
    assert requests[-1]["bearer_sha256"] == hashlib.sha256(token.encode()).hexdigest()
    assert requests[-1]["account_header"] == "acct-fake"


def test_no_token_leaves_the_login_file(docker, image, codex_case):  # noqa: F811
    session, broker, _ = codex_case
    folder = setup_login(session)
    old_tokens = tuple(
        json.loads(codex_login_path(folder).read_text())["tokens"][k]
        for k in ("id_token", "access_token", "refresh_token")
    )
    inspected = []

    def inspect(identifier, _):
        data = json.loads(docker.run("inspect", identifier).stdout)[0]
        inspected.append(data)

    outcomes = []

    def run():
        with loan(session) as borrowed:
            outcomes.append(
                execute(
                    docker,
                    image,
                    codex_case,
                    [{"text": OLD + " " + NEW, "hang": True}],
                    loan=borrowed,
                    on_started=inspect,
                )
            )

    thread = threading.Thread(target=run)
    thread.start()
    try:
        deadline = time.monotonic() + 45
        while not (session.data_dir / "turn-two").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert (session.data_dir / "turn-two").exists()
        refreshed = json.loads(codex_login_path(folder).read_text())
        new_tokens = tuple(refreshed["tokens"][k] for k in ("id_token", "access_token", "refresh_token"))
        tokens = set(old_tokens + new_tokens)
        listing = broker.sandbox.run(("find", "/workspace", "-type", "f"), 20)
        assert listing.exit_code == 0 and not listing.truncated and listing.stdout.strip()
        for path in listing.stdout.splitlines():
            content = broker.sandbox.read_file(path)
            assert content.exit_code == 0 and not content.truncated
            assert all(token not in content.stdout for token in tokens)
    finally:
        (session.data_dir / "release").touch()
        thread.join(timeout=90)
    assert not thread.is_alive() and len(outcomes) == 1
    outcome = outcomes[0]
    assert outcome.exit_code == 0 and len(inspected) == 1
    assert all(item["Destination"] != "/run/secret/token" for item in inspected[0]["Mounts"])
    environment = json.dumps(inspected[0]["Config"]["Env"])
    assert all(token not in environment for token in tokens)
    for data in ((session.run_path / "session.json").read_bytes(), outcome.spool_path.read_bytes()):
        assert all(token.encode() not in data for token in tokens)
    assert stdout(outcome).count("[redacted]") >= 2


def test_unknown_extinction_keeps_the_marker_for_recovery(docker, image, codex_case, monkeypatch):  # noqa: F811
    session = codex_case[0]
    folder = setup_login(session)
    original = codex_login_path(folder).read_bytes()
    terminate = controller.terminate
    started = []
    stopped = []
    stop = threading.Event()
    outcomes = []

    def unknown(*args):
        state = json.loads(docker.run("inspect", "--format", "{{json .State}}", started[0]).stdout)
        stopped.append(state["Running"])
        receipt = terminate(*args)
        assert receipt.extinction == "confirmed" and not find(docker, session.attempt_id)
        return ExtinctionReceipt(extinction="unknown", survivors=0, exit_code=None)

    def run():
        with loan(session) as borrowed:
            outcomes.append(
                execute(
                    docker,
                    image,
                    codex_case,
                    [{"text": "done", "hang": True}],
                    stop=stop,
                    loan=borrowed,
                    on_started=lambda identifier, _: started.append(identifier),
                )
            )

    monkeypatch.setattr(controller, "terminate", unknown)
    thread = threading.Thread(target=run)
    thread.start()
    try:
        deadline = time.monotonic() + 45
        while not (session.data_dir / "turn-two").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert (session.data_dir / "turn-two").exists()
    finally:
        stop.set()
        thread.join(timeout=90)
    assert not thread.is_alive() and len(outcomes) == 1
    assert stopped == [True] and outcomes[0].extinction == "unknown"
    assert codex_login_path(folder).read_bytes() != original
    assert (folder / "login.runs" / session.run_path.parent.name).exists()
    with loan(session):
        matched = json.loads(codex_login_path(folder).read_text())["tokens"]["refresh_token"] == NEW
        assert matched
    assert not (folder / "login.runs" / session.run_path.parent.name).exists()
