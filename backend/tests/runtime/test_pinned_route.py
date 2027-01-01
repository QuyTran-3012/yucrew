"""Route ghim đi từ claim tới runtime, không cần Docker."""

from types import SimpleNamespace

import pytest
from sqlalchemy import func, select, update

from aegisflow.contracts.entities import ErrorKind
from aegisflow.db import tables as t
from aegisflow.orchestration.claim import Lease
from aegisflow.runtime import cli_adapter as module
from aegisflow.runtime import gates
from aegisflow.settings import Settings
from tests.orchestration.conftest import *  # noqa: F403
from tests.orchestration.test_claim_route import account, llm_seed, profile, routed  # noqa: F401
from tests.runtime.conftest import supported_cli_version
from tests.runtime.test_claude_adapter import fake_adapter
from tests.usage.test_worker_budget import model_case  # noqa: F401


@pytest.fixture
def pinned(engine, db, llm_seed, tmp_path, monkeypatch):  # noqa: F811
    profile(engine, "claude")
    p, r, run = llm_seed()
    with engine.begin() as conn:
        account(conn, kind="api_key")
        lease = routed(conn, p, run)
        assert isinstance(lease, Lease)
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.id == lease.attempt_id)).one()
        stage = conn.scalar(select(t.stage_run.c.stage_id).where(t.stage_run.c.id == run))
    return make_runtime(engine, tmp_path, monkeypatch, lease, attempt, stage)


def make_runtime(engine, tmp_path, monkeypatch, lease, attempt, stage):
    from aegisflow.execution.adapter import PinnedRoute

    identity = attempt.account_id
    p, r, run = attempt.project_id, attempt.request_id, attempt.stage_run_id
    calls = []

    def called(*args, **kwargs):
        calls.append(args[1])
        return SimpleNamespace(extinction="confirmed", exit_code=0, reason="exited")

    adapter, data = fake_adapter(tmp_path, monkeypatch, called)
    # Giữ tài nguyên giả, khôi phục các cổng và sổ runtime thật.
    for name in ("may_spawn", "account_lock", "open_attempt", "close_attempt"):
        monkeypatch.setattr(module, name, getattr(gates, name))
    monkeypatch.setattr(adapter, "_remove", lambda *args: None)
    adapter.engine = engine
    adapter.account_id = identity
    adapter.profile_id = "claude-linux"
    version = supported_cli_version("claude")
    adapter.binary = lambda: module.BinaryIdentity(path="fake", sha256="a" * 64, version=version)
    key = tmp_path / "key"
    key.write_text("fake")
    adapter.settings = Settings(database_url="postgresql://unused", data_dir=tmp_path, key_file=key)
    folder = tmp_path / "runtime/accounts" / identity
    folder.mkdir(exist_ok=True)
    token = folder / "token"
    if not token.exists():
        token.write_text("fake-" + identity)
    token.chmod(0o600)
    route = PinnedRoute(
        cli=attempt.cli,
        model=attempt.model,
        account_id=identity,
        account_epoch=attempt.account_epoch,
        reason=attempt.route_reason,
        rule_version=attempt.route_rule_version,
    )
    data = data.model_copy(
        update=dict(
            project_id=p,
            request_id=r,
            run_id=run,
            stage_id=stage,
            attempt_id=lease.attempt_id,
            generation=lease.generation,
            route=route,
        )
    )
    return adapter, data, calls, token


def test_runtime_records_exact_route(engine, pinned, tmp_path):
    adapter, data, calls, _ = pinned
    data = data.model_copy(update={"route": data.route.model_copy(update={"effort": "low"})})
    result = adapter.run(data, tmp_path / "out", lambda: False)
    assert result.error_kind is None
    assert len(calls) == 1
    assert calls[0].model == data.route.model
    assert calls[0].effort == "low"
    assert calls[0].token_path.parent.name == data.route.account_id
    with engine.connect() as conn:
        row = conn.execute(select(t.runtime_attempt)).one()
    assert (
        row.cli,
        row.model,
        row.account_id,
        row.account_epoch,
        row.route_reason,
        row.route_rule_version,
    ) == (
        data.route.cli,
        data.route.model,
        data.route.account_id,
        data.route.account_epoch,
        data.route.reason,
        data.route.rule_version,
    )


@pytest.mark.parametrize(
    "failure", ["epoch", "missing", "busy", "revoked", "empty", "symlink", "mode", "invalid"]
)
def test_pinned_route_refusal_before_resources(engine, pinned, tmp_path, caplog, failure):
    adapter, data, calls, token = pinned
    with engine.begin() as conn:
        if failure == "epoch":
            conn.execute(update(t.runtime_account).values(epoch=t.runtime_account.c.epoch + 1))
        elif failure == "revoked":
            conn.execute(update(t.runtime_account).values(status="revoked", revoked_at=func.now()))
    if failure == "missing":
        token.unlink()
    elif failure == "empty":
        token.write_bytes(b"")
    elif failure == "mode":
        token.chmod(0o644)
    elif failure == "invalid":
        token.write_bytes(b"fake" + bytes((0,)))
    elif failure == "symlink":
        other = token.with_name("other")
        token.rename(other)
        token.symlink_to(other.name)
    with engine.begin() as lock:
        if failure == "busy":
            assert gates.account_lock(lock, data.route.account_id)
        result = adapter.run(data, tmp_path / "out", lambda: False)
    expected = ErrorKind.CRASH if failure in ("epoch", "busy") else ErrorKind.AUTH
    assert result.error_kind == expected
    assert result.model_called is False
    assert calls == []
    with engine.connect() as conn:
        assert conn.execute(select(t.runtime_attempt)).first() is None
        row = conn.execute(select(t.runtime_account)).one()
        assert row.needs_signin_at is None
    if failure in ("epoch", "busy"):
        assert ("account_epoch_changed" if failure == "epoch" else "account_busy") in caplog.text


@pytest.mark.parametrize(
    "changes,runs",
    [
        ({}, True),
        ({"max_parallel": 1}, False),
        ({"quota_exhausted_at": func.now(), "next_try_at": func.now()}, False),
    ],
)
def test_adapter_rechecks_limit_after_claim(
    engine,
    pinned,
    llm_seed,  # noqa: F811
    tmp_path,
    caplog,
    changes,
    runs,  # noqa: F811
):
    """Trần có thể bị hạ, hoặc quota cạn, giữa lúc claim và lúc mở runtime."""
    adapter, data, calls, _ = pinned
    p, _, run = llm_seed()
    with engine.begin() as conn:
        assert isinstance(routed(conn, p, run), Lease)
        if changes:
            conn.execute(update(t.runtime_account).values(**changes))
    result = adapter.run(data, tmp_path / "out", lambda: False)
    if runs:
        assert result.error_kind is None and len(calls) == 1
        return
    assert result.error_kind == ErrorKind.CRASH and result.model_called is False
    assert calls == [] and "account_busy" in caplog.text
    with engine.connect() as conn:
        assert conn.execute(select(t.runtime_attempt)).first() is None


def test_execute_loads_route_from_claimed_attempt(engine, db, model_case, tmp_path):  # noqa: F811
    from aegisflow.execution.fake_adapter import FakeAdapter
    from aegisflow.orchestration.execute import run_stage
    from tests.orchestration.conftest import REGISTRY
    from tests.orchestration.test_claim_route import policy

    profile(engine, "claude")
    p, _, run, store = model_case()
    with engine.begin() as conn:
        identity = account(conn)
        conn.execute(
            t.assignment.insert().values(
                scope="stage",
                item=run.stage_id,
                level="",
                choices=[{"account_id": identity, "model": "strong", "effort": "medium"}],
                revision=1,
                changed_by="owner",
            )
        )
    seen = []

    class Capturing(FakeAdapter):
        def run(self, stage_input, output_dir, stop):
            seen.append(stage_input.route)
            return super().run(stage_input, output_dir, stop)

    assert (
        run_stage(engine, store, Capturing(REGISTRY), REGISTRY, policy(), p, run.id, "worker") == "accepted"
    )
    assert len(seen) == 1 and seen[0] is not None
    with engine.connect() as conn:
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.stage_run_id == run.id)).one()
    assert seen[0].model_dump() == dict(
        cli=attempt.cli,
        model=attempt.model,
        effort="medium",
        account_id=attempt.account_id,
        account_epoch=attempt.account_epoch,
        reason=attempt.route_reason,
        rule_version=attempt.route_rule_version,
    )


def test_pinned_route_waits_for_short_advisory_lock(engine, pinned, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    adapter, data, calls, _ = pinned
    started = Event()
    original = module.account_lock

    def observed(conn, identity):
        acquired = original(conn, identity)
        started.set()
        return acquired

    monkeypatch.setattr(module, "account_lock", observed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with engine.begin() as conn:
            assert gates.account_lock(conn, data.route.account_id)
            pending = pool.submit(adapter.run, data, tmp_path / "out", lambda: False)
            assert started.wait(5)
        result = pending.result(timeout=10)
    assert result.error_kind is None
    assert len(calls) == 1
