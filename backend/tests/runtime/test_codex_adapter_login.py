"""Kiểm tra chọn credential trước khi cấp tài nguyên."""

import base64
import hashlib
import json
import multiprocessing
import threading
import time
from types import SimpleNamespace
from typing import cast

import pytest
from sqlalchemy import select

from aegisflow.db import tables as t
from aegisflow.execution.adapter import StageInput
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.orchestration.recovery import ExpiredLease, recover
from aegisflow.runtime import cli_adapter
from aegisflow.runtime.cli_adapter import credential_for
from aegisflow.runtime.docker import Docker
from aegisflow.runtime.driver import driver_for
from aegisflow.runtime.login import LoginRejected, codex_login_path
from aegisflow.runtime.observe import runtime_probe
from aegisflow.settings import Settings
from tests.orchestration.conftest import *  # noqa: F403
from tests.usage.test_worker_budget import REGISTRY, model_case, reservation  # noqa: F401

from .routed_lab import make_lab  # noqa: F401
from .test_claude_adapter import PAST
from .test_controller import session_root  # noqa: F401

OLD = "made-up-" + "refresh-old"
NEW = "made-up-" + "refresh-1"


@pytest.mark.parametrize("cli", ["claude", "codex"])
def test_api_key_selected(tmp_path, cli):
    (tmp_path / "token").write_text("fake")
    assert credential_for(tmp_path, cli, "api_key") == "api_key"


@pytest.mark.parametrize("case", ["missing", "both", "broken", "claude"])
def test_invalid_credential_refused(tmp_path, case):
    if case in ("both", "broken", "claude"):
        (tmp_path / "auth.json").write_text("{}")
    if case == "both":
        (tmp_path / "token").write_text("fake")
    with pytest.raises(LoginRejected):
        credential_for(tmp_path, "claude" if case == "claude" else "codex")


@pytest.mark.parametrize("case", ["missing", "both", "broken", "claude"])
def test_invalid_account_returns_auth_before_docker(tmp_path, engine, db, case):
    account = tmp_path / "runtime/accounts/account"
    account.mkdir(parents=True)
    if case != "missing":
        (account / "auth.json").write_text("{}")
    if case == "both":
        (account / "token").write_text("fake")
    adapter = object.__new__(cli_adapter.CliAdapter)
    adapter.settings = Settings(database_url="postgresql://unused", data_dir=tmp_path)
    adapter.account_id = "account"
    adapter.engine = engine  # không có dòng tài khoản nào
    adapter.driver = driver_for("claude" if case == "claude" else "codex")
    adapter.binary = lambda: pytest.fail("unexpected_binary")
    result = adapter.run(cast(StageInput, SimpleNamespace(route=None)), tmp_path, lambda: False)
    assert result.error_kind == "auth" and result.model_called is False


def test_chatgpt_selected(tmp_path):
    data = {
        "auth_mode": "chatgpt",
        "OPENAI_API_KEY": None,
        "last_refresh": "2020",
        "tokens": {key: "fake" for key in ("id_token", "access_token", "refresh_token", "account_id")},
    }
    (tmp_path / "auth.json").write_text(json.dumps(data))
    assert credential_for(tmp_path, "codex") == "chatgpt"
    with pytest.raises(LoginRejected):
        credential_for(tmp_path, "claude")


@pytest.mark.parametrize("credential", ["api_key", "chatgpt"])
def test_network_uses_credential_hosts(monkeypatch, credential):
    observed = []

    def network(_docker, _request, allow, *, pool):
        observed.extend(item.host for item in allow)
        return SimpleNamespace(start=lambda: None, close=lambda: None)

    monkeypatch.setattr(cli_adapter, "RequestNetwork", network)
    driver = driver_for("codex")
    adapter = object.__new__(cli_adapter.CliAdapter)
    adapter.driver, adapter.docker = driver, cast(Docker, None)
    with adapter._network("request", credential):
        pass
    assert tuple(observed) == (() if credential == "api_key" else driver.hosts(credential))


def expired_login(lab):
    def part(value):
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

    token = part({"alg": "none"}) + "." + part({"exp": int(time.time()) - 3600}) + ".c2ln"
    account = lab.data / "runtime/accounts" / lab.account
    (account / "token").unlink()
    data = {
        "auth_mode": "chatgpt",
        "OPENAI_API_KEY": None,
        "tokens": {"id_token": token, "access_token": token, "refresh_token": OLD, "account_id": "acct-fake"},
        "last_refresh": "2020-01-01T00:00:00Z",
    }
    (account / "auth.json").write_text(json.dumps(data))
    return account


def wait_for(predicate, thread, seconds=120):  # preparation only; loaded machines are slow
    deadline = time.monotonic() + seconds
    while not predicate():
        assert thread.is_alive() and time.monotonic() < deadline
        time.sleep(0.02)


def records(path):
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_complete_codex_adapter_run_refreshes_and_books_once(engine, make_lab):  # noqa: F811
    lab = make_lab(cli="codex")
    account = expired_login(lab)
    lab.stub(TURNS='[{"text":"done"}]')
    assert lab.run() == "accepted"
    assert reservation(engine, lab.case[2]).spent_tokens == 48
    assert json.loads(codex_login_path(account).read_text())["tokens"]["refresh_token"] == NEW
    assert records(lab.root / "refreshes.jsonl") == [OLD]
    assert not (account / "login.run").exists()
    assert all(
        not (lab.data / "runtime" / row["container_name"] / "home/codex/auth.json").exists()
        for row in lab.runtime()
    )
    assert lab.leftovers() == []


def test_two_codex_runs_serialize_login_before_resources(engine, docker, make_lab):  # noqa: F811
    lab = make_lab(cli="codex")
    account = expired_login(lab)
    lab.stub(TURNS='[{"hang":true},{"text":"done"}]')
    first, second = [], []
    one = threading.Thread(target=lambda: first.append(lab.run()))
    other = make_lab(name="b", cli="codex", account_id=lab.account, network_name=lab.network_name)
    two = threading.Thread(target=lambda: second.append(other.run()))
    one.start()
    try:
        wait_for(lambda: (lab.root / "turn-two").exists(), one)
        two.start()
        wait_for(lambda: len(other.runtime()) == 1, two)
        pending = other.runtime()[0]
        active = lab.runtime()[0]
        assert docker.owned("container", attempt=active["attempt_id"])
        assert docker.owned("container", attempt=pending["attempt_id"]) == ()
        assert docker.owned("volume", attempt=pending["attempt_id"]) == ()
        assert docker.owned("network", attempt=pending["attempt_id"]) == ()
        (lab.root / "release").touch()
        one.join(45)
        two.join(45)
    finally:
        (lab.root / "release").touch()
        one.join(45)
        if two.ident is not None:
            two.join(45)
    assert not one.is_alive() and not two.is_alive()
    assert first == ["accepted"] and second == ["accepted"]
    assert records(lab.root / "refreshes.jsonl") == [OLD]
    requests = records(lab.root / "requests.jsonl")
    assert len(requests) == 2
    refreshed = json.loads(codex_login_path(account).read_text())["tokens"]["access_token"]
    assert requests[-1]["bearer_sha256"] == hashlib.sha256(refreshed.encode()).hexdigest()


def test_stopped_codex_run_exits_while_waiting_for_login(make_lab):  # noqa: F811
    lab = make_lab(cli="codex")
    account = expired_login(lab)
    lab.stub(TURNS='[{"hang":true},{"text":"done"}]')
    first, second = [], []
    one = threading.Thread(target=lambda: first.append(lab.run()))
    stop = threading.Event()
    other = make_lab(name="b", cli="codex", account_id=lab.account, network_name=lab.network_name)
    two = threading.Thread(target=lambda: second.append(other.run(stop=stop.is_set)))
    one.start()
    try:
        wait_for(lambda: (lab.root / "turn-two").exists(), one)
        two.start()
        wait_for(lambda: len(other.runtime()) == 1, two)
        started = time.monotonic()
        stop.set()
        two.join(2)
        assert not two.is_alive() and time.monotonic() - started < 2
        (lab.root / "release").touch()
        one.join(45)
    finally:
        stop.set()
        (lab.root / "release").touch()
        one.join(45)
        if two.ident is not None:
            two.join(2)
    assert first == ["accepted"] and len(second) == 1
    assert other.seen.result.model_called is False
    assert records(lab.root / "refreshes.jsonl") == [OLD]
    assert not (account / "login.run").exists()


def test_killed_codex_worker_wait_can_stop_then_recovers_refreshed_login(engine, docker, make_lab):  # noqa: F811
    lab = make_lab(cli="codex")
    account = expired_login(lab)
    lab.stub(TURNS='[{"hang":true},{"text":"done"}]')
    worker = multiprocessing.get_context("fork").Process(target=lab.run_and_die)
    worker.start()
    try:
        wait_for(lambda: records(lab.root / "refreshes.jsonl") == [OLD], worker)
        wait_for(lambda: (lab.root / "turn-two").exists(), worker)
    finally:
        worker.kill()
        worker.join(5)
    assert len(lab.runtime()) == 1
    refreshed = json.loads(codex_login_path(account).read_text())["tokens"]["access_token"]
    project, request, run, _ = lab.case
    other = make_lab(name="b", cli="codex", account_id=lab.account, network_name=lab.network_name)
    owned = tuple(docker.owned(kind) for kind in ("container", "volume", "network"))
    before = []
    stop = threading.Event()
    waiting = threading.Thread(target=lambda: before.append(other.run(stop=stop.is_set)))
    waiting.start()
    try:
        wait_for(lambda: len(other.runtime()) == 1, waiting)
        assert waiting.is_alive()
        assert tuple(docker.owned(kind) for kind in ("container", "volume", "network")) == owned
    finally:
        stop.set()
        waiting.join(5)
    assert not waiting.is_alive()
    assert before == ["stopped"] and other.seen.result.model_called is False
    assert other.seen.result.error_kind == "crash"
    assert tuple(docker.owned(kind) for kind in ("container", "volume", "network")) == owned
    with engine.begin() as conn:
        row = conn.execute(select(t.attempt).where(t.attempt.c.stage_run_id == run.id)).one()
        conn.execute(t.attempt.update().where(t.attempt.c.id == row.id).values(lease_expires_at=PAST))
    expired = ExpiredLease(
        project_id=project, request_id=request, run_id=run.id, attempt_id=row.id, generation=row.generation
    )
    decision = recover(
        engine,
        expired,
        runtime_probe(engine, docker, data_dir=lab.data, registry=REGISTRY),
        registry=REGISTRY,
        policy=EnginePolicy(),
    )
    assert decision.action == "requeued"
    (lab.root / "release").touch()
    final = make_lab(name="c", cli="codex", account_id=lab.account, network_name=lab.network_name)
    assert final.run() == "accepted"
    requests = records(lab.root / "requests.jsonl")
    assert requests[-1]["bearer_sha256"] == hashlib.sha256(refreshed.encode()).hexdigest()


def test_two_fresh_codex_adapters_share_without_renewal(engine, docker, make_lab):  # noqa: F811
    from datetime import UTC, datetime

    from tests.runtime.test_codex_login import jwt

    lab = make_lab(cli="codex")
    account = expired_login(lab)
    data = json.loads((account / "auth.json").read_bytes())
    data["tokens"]["access_token"] = jwt(int(time.time()) + 7200)
    data["last_refresh"] = datetime.now(UTC).isoformat()
    (account / "auth.json").write_text(json.dumps(data))
    lab.stub(TURNS='[{"hang":true},{"hang":true}]')
    other = make_lab(name="b", cli="codex", account_id=lab.account, network_name=lab.network_name)
    outcomes = []
    threads = [
        threading.Thread(target=lambda current=current: outcomes.append(current.run()))
        for current in (lab, other)
    ]
    try:
        threads[0].start()
        wait_for(lambda: (lab.root / "turn-two").exists(), threads[0])
        threads[1].start()
        wait_for(lambda: len(records(lab.root / "requests.jsonl")) == 2, threads[1])
        assert len(tuple((account / "login.runs").iterdir())) == 2
        assert docker.owned("container", attempt=other.runtime()[0]["attempt_id"])
        assert records(lab.root / "refreshes.jsonl") == []
    finally:
        (lab.root / "release").touch()
        for thread in threads:
            if thread.ident is not None:
                thread.join(90)
    assert all(not thread.is_alive() for thread in threads)
    assert outcomes == ["accepted", "accepted"]
    assert records(lab.root / "refreshes.jsonl") == []
