import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import select, text, update

from aegisflow.context import agent_versions as av
from aegisflow.db import tables as t
from aegisflow.orchestration import worker
from aegisflow.orchestration.claim import Lease, NotClaimed, claim
from tests.api.test_gate_scope import profile
from tests.context.test_agent_versions import product as product
from tests.orchestration.test_claim_route import NOW, account
from tests.orchestration.test_claim_route import llm_seed as llm_seed


def capture(monkeypatch, tmp_path, values, version="a" * 64):
    captured = {}
    monkeypatch.setattr(sys, "argv", ["worker", "--once"])
    for name in ("CLAUDE_ACCOUNT", "CODEX_ACCOUNT", "CODEX_MODEL_CHEAP", "CODEX_MODEL_STRONG"):
        monkeypatch.delenv("YUCREW_" + name, raising=False)
    for name, value in (values | {"DATABASE_URL": "postgresql://unused", "DATA_DIR": str(tmp_path)}).items():
        monkeypatch.setenv("YUCREW_" + name, value)
    monkeypatch.setattr(worker, "load_registry", lambda root: SimpleNamespace())
    monkeypatch.setattr(
        worker, "make_engine", lambda url: SimpleNamespace(begin=lambda: nullcontext(object()))
    )
    monkeypatch.setattr(worker, "resolve_effective_settings", lambda _conn, settings: settings)
    monkeypatch.setattr(worker, "run_revision", lambda _conn: 0)
    monkeypatch.setattr(worker, "mark_applied", lambda _conn, _service, _revision: None)
    monkeypatch.setattr(worker.shutil, "which", lambda name: None)
    monkeypatch.setattr(worker, "load_context_config", lambda *args: object())
    monkeypatch.setattr(
        worker.agent_versions, "installed_bundle", lambda *args: SimpleNamespace(version=version)
    )
    monkeypatch.setattr(worker.agent_versions, "save", lambda *args: None)
    monkeypatch.setattr(worker, "certified_binary", lambda *args: None)
    monkeypatch.setattr(
        worker, "RoutedAdapter", lambda *args, **kwargs: captured.update(builders=kwargs["builds"])
    )
    monkeypatch.setattr(worker, "SystemStages", lambda *args, **kwargs: object())

    class Service:
        worker_id = "test-worker"

        def __init__(self, *args, **kwargs):
            captured["policy"] = args[4]

        def run(self, once):
            assert once

    monkeypatch.setattr(worker, "WorkerService", Service)
    monkeypatch.setattr("aegisflow.ask_manager.service.ask_cycle", lambda *args: object())
    assert worker.main() == 0
    return captured


def test_real_worker_enables_selection_and_builders(monkeypatch, tmp_path):
    result = capture(
        monkeypatch,
        tmp_path,
        {
            "EXECUTION": "claude",
            "CODEX_PATH": "/fake/codex",
            "CODEX_MODEL_CHEAP": "cheap",
            "CODEX_MODEL_STRONG": "strong",
        },
    )
    assert set(result["builders"]) == {"claude", "codex"}
    policy = result["policy"]
    assert policy.select_accounts
    assert policy.subject_version == "a" * 64
    assert set(policy.model_defaults) == {
        ("claude", "cheap", "claude-haiku-5-5"),
        ("claude", "strong", "claude-sonnet-5-6"),
        ("codex", "cheap", "cheap"),
        ("codex", "strong", "strong"),
    }


def test_legacy_accounts_are_ignored_in_one_log(monkeypatch, tmp_path, caplog):
    caplog.set_level("INFO", logger=worker.__name__)
    first, second = uuid4().hex, uuid4().hex
    capture(monkeypatch, tmp_path, {"EXECUTION": "claude", "CLAUDE_ACCOUNT": first, "CODEX_ACCOUNT": second})
    records = [r for r in caplog.records if "ignored" in r.getMessage()]
    assert len(records) == 1
    assert first not in caplog.text and second not in caplog.text
    caplog.clear()
    capture(monkeypatch, tmp_path, {"EXECUTION": "claude"})
    assert "ignored" not in caplog.text


def test_codex_without_models_and_simulation(monkeypatch, tmp_path):
    result = capture(monkeypatch, tmp_path, {"EXECUTION": "claude", "CODEX_PATH": "/fake/codex"})
    assert "codex" in result["builders"]
    assert all(cli != "codex" for cli, _, _ in result["policy"].model_defaults)
    assert not capture(monkeypatch, tmp_path, {"EXECUTION": "simulated"})["policy"].select_accounts


def test_captured_policy_claims_one_checked_codex_account(
    monkeypatch, tmp_path, engine, db, llm_seed, product
):
    bundle = av.installed_bundle(*product)
    with engine.begin() as conn:
        av.save(conn, bundle, "installed", bundle.version)
    policy = capture(
        monkeypatch,
        tmp_path,
        {"EXECUTION": "claude", "CODEX_PATH": "/fake/codex", "CODEX_MODEL_STRONG": "strong"},
        version=bundle.version,
    )["policy"]
    profile(engine, "codex")
    first = llm_seed()
    second = llm_seed(project=first[0])
    with engine.begin() as conn:
        identity = account(conn, cli="codex", max_parallel=1)
        conn.execute(
            update(t.request)
            .where(t.request.c.id.in_((first[1], second[1])))
            .values(agent_version=bundle.version)
        )
    barrier = Barrier(2, timeout=10)

    def race(seed):
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '5s'"))
            barrier.wait()
            return claim(conn, seed[0], seed[2], "worker", policy=policy, now=NOW)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = tuple(pool.map(race, (first, second)))
    assert sum(isinstance(result, Lease) for result in results) == 1
    assert next(result.reason for result in results if isinstance(result, NotClaimed)) == "busy"
    with engine.connect() as conn:
        assert conn.scalar(select(t.attempt.c.account_id)) == identity
        assert conn.scalar(select(t.runtime_account.c.needs_signin_at)) is None


def test_quota_scan_only_with_account_selection_after_redelivery(monkeypatch, tmp_path):
    from unittest.mock import MagicMock

    from aegisflow.orchestration import quota_wait
    from aegisflow.orchestration.policy import EnginePolicy

    for enabled in (False, True):
        calls = []
        service = worker.WorkerService(
            MagicMock(), MagicMock(), MagicMock(), MagicMock(), EnginePolicy(select_accounts=enabled), ""
        )
        for name in ("_beat", "_repositories", "_relay", "_recover", "_sweep", "_fairness"):
            monkeypatch.setattr(service, name, lambda: None)
        service._next_probe = float("inf")
        monkeypatch.setattr(service, "_redeliver", lambda calls=calls: calls.append("redeliver"))
        monkeypatch.setattr(
            quota_wait, "wake_ready", lambda *args, calls=calls, **kwargs: calls.append("wake")
        )
        service.tick()
        service.tick()
        assert calls == (["redeliver", "wake"] if enabled else ["redeliver"])


def test_npm_codex_script_becomes_the_native_file(tmp_path):
    from aegisflow.settings import Settings

    package = tmp_path / "lib/codex"
    script = package / "bin/codex.js"
    native = package / "node_modules/@openai/codex-linux-x64/vendor/x86_64-unknown-linux-musl/bin/codex"
    for path, content in ((script, b"#!/usr/bin/env node\n"), (native, b"\x7fELF" + bytes(60))):
        path.parent.mkdir(parents=True)
        path.write_bytes(content)
        path.chmod(0o755)
    link = tmp_path / "codex"
    link.symlink_to(script)

    def resolved(path):
        return worker._native_codex(
            Settings(database_url="postgresql://unused", data_dir=tmp_path, codex_path=path)
        ).codex_path

    assert resolved(link) == native
    assert resolved(None) is None
    other = tmp_path / "missing"
    assert resolved(other) == other
