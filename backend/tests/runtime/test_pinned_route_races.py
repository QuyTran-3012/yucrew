"""Tranh khóa claim và thay credential bằng hai kết nối thật."""

from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from threading import Barrier
from time import monotonic

import pytest
from sqlalchemy import func, insert, select, text, update

from aegisflow.db import tables as t
from aegisflow.orchestration.claim import Lease, NotClaimed
from aegisflow.runtime import accounts as a
from aegisflow.runtime.sealed_box import WorkerBox
from tests.orchestration.conftest import *  # noqa: F403
from tests.orchestration.test_claim_route import llm_seed, profile, routed  # noqa: F401
from tests.runtime.test_accounts import intend, owner, passed  # noqa: F401
from tests.runtime.test_pinned_route import make_runtime


@pytest.fixture
def replacement(engine, db, llm_seed, tmp_path, owner):  # noqa: F811
    profile(engine, "claude")
    box = WorkerBox(engine, tmp_path)
    a.process_save(engine, tmp_path, box, intend(engine, owner, passed(engine, box, owner)))
    with engine.begin() as conn:
        identity = conn.scalar(select(t.runtime_account.c.id))
        for model in ("cheap", "strong"):
            conn.execute(
                insert(t.runtime_account_model).values(
                    allowed=True,
                    account_id=identity,
                    model=model,
                    status="available",
                    source="fake",
                    checked_at=func.now(),
                )
            )
    item = passed(engine, box, owner, account_id=identity)
    return box, identity, item, llm_seed()


def blocked(engine, pid):
    deadline = monotonic() + 5
    with engine.connect() as conn:
        while monotonic() < deadline:
            if conn.scalar(select(func.cardinality(func.pg_blocking_pids(pid)))):
                return
    pytest.fail("contender_did_not_wait_for_row")


def contender(engine, barrier, pids, operation):
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL lock_timeout = '8s'"))
        pids.put(conn.scalar(select(func.pg_backend_pid())))
        barrier.wait()
        return operation(conn)


def test_claim_then_save_waits_preserves_credential_until_end(
    engine,
    replacement,
    tmp_path,
    owner,  # noqa: F811
    monkeypatch,
):
    box, identity, item, (p, r, run) = replacement
    token = tmp_path / "runtime/accounts" / identity / "token"
    old = token.read_bytes()
    barrier, pids = Barrier(2, timeout=10), Queue()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with engine.begin() as conn:
            lease = routed(conn, p, run)
            assert isinstance(lease, Lease)
            attempt = conn.execute(select(t.attempt)).one()
            stage = conn.scalar(select(t.stage_run.c.stage_id))
            future = pool.submit(
                contender,
                engine,
                barrier,
                pids,
                lambda c: a.save_draft(c, owner, item["id"], item["revision"], item["fingerprint"]),
            )
            barrier.wait()
            blocked(engine, pids.get(timeout=5))
        intent = future.result(timeout=10)
    with pytest.raises(a.AccountError, match="account_busy"):
        a.process_save(engine, tmp_path, box, intent)
    assert bool(token.read_bytes() == old)
    adapter, data, calls, _ = make_runtime(engine, tmp_path, monkeypatch, lease, attempt, stage)
    result = adapter.run(data, tmp_path / "out", lambda: False)
    assert result.error_kind is None and len(calls) == 1
    assert bool(token.read_bytes() == old)
    with engine.begin() as conn:
        conn.execute(update(t.attempt).values(ended_at=func.now(), holds_write=False))
    assert a.process_save(engine, tmp_path, box, intent)
    assert bool(token.read_bytes() != old)
    with engine.connect() as conn:
        assert conn.scalar(select(t.runtime_account_save_intent.c.state)) == "confirmed"


def test_save_intent_then_claim_waits_and_observes_busy(engine, replacement, owner):  # noqa: F811
    _, _, item, (p, _, run) = replacement
    barrier, pids = Barrier(2, timeout=10), Queue()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with engine.begin() as conn:
            a.save_draft(conn, owner, item["id"], item["revision"], item["fingerprint"])
            future = pool.submit(contender, engine, barrier, pids, lambda c: routed(c, p, run))
            barrier.wait()
            blocked(engine, pids.get(timeout=5))
        result = future.result(timeout=10)
    assert isinstance(result, NotClaimed) and result.reason == "busy"
    with engine.connect() as conn:
        assert conn.execute(select(t.attempt)).first() is None
        assert conn.scalar(select(t.runtime_account.c.needs_signin_at)) is None


def test_claim_then_revoke_waits_and_refuses_busy(engine, replacement):
    _, identity, _, (p, _, run) = replacement
    barrier, pids = Barrier(2, timeout=10), Queue()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with engine.begin() as conn:
            assert isinstance(routed(conn, p, run), Lease)
            future = pool.submit(contender, engine, barrier, pids, lambda c: a.revoke_row(c, identity, None))
            barrier.wait()
            blocked(engine, pids.get(timeout=5))
        with pytest.raises(a.AccountError, match="account_busy"):
            future.result(timeout=10)
    with engine.connect() as conn:
        assert conn.scalar(select(t.runtime_account.c.status)) == "active"


def test_scan_and_reset_respect_claim_before_runtime(engine, replacement, tmp_path, owner):  # noqa: F811
    box, identity, item, (p, _, run) = replacement
    with engine.begin() as conn:
        assert isinstance(routed(conn, p, run), Lease)
    token = tmp_path / "runtime/accounts" / identity / "token"
    token.unlink()
    a.check_credentials(engine, tmp_path)
    with engine.connect() as conn:
        assert conn.scalar(select(t.runtime_account.c.needs_signin_at)) is None
    intend(engine, owner, item)
    with pytest.raises(a.AccountError, match="account_busy"):
        a.reset_box(engine, tmp_path)
