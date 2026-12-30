"""Sự cố sau khi đổi tài khoản trong cùng CLI."""

import multiprocessing
import os
import sys
from pathlib import Path

import pytest
from sqlalchemy import func, select, update

from aegisflow.api.artifacts import ArtifactScope, prepare
from aegisflow.api.blobs import BlobStore
from aegisflow.contracts.usage import UsageRecord
from aegisflow.db import tables as t
from aegisflow.db.engine import make_engine
from aegisflow.orchestration.claim import Lease, NotClaimed, claim
from aegisflow.orchestration.commit import LeaseLost, accept
from aegisflow.orchestration.recovery import ExpiredLease, recover
from aegisflow.usage.reserve import settle
from tests.api.test_controls import control
from tests.orchestration.conftest import REGISTRY
from tests.orchestration.test_claim_route import account, policy, profile
from tests.orchestration.test_quota_wait import Adapter, llm_seed, model_case, run  # noqa: F401


def changed(engine, make_case, *, partial=False, project=None):
    profile(engine, "claude")
    case = make_case(project=project)
    with engine.begin() as conn:
        first = account(conn, position=1)
        second = account(conn, position=2)

    class Partial(Adapter):
        def run(self, stage_input, output_dir, stop):
            result = super().run(stage_input, output_dir, stop)
            return result.model_copy(update={"receipts": (), "usage_complete": False}) if partial else result

    adapter = Partial(engine)
    run(engine, case, adapter)
    data = adapter.seen[0]
    with engine.connect() as conn:
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.id == data.attempt_id)).one()
    lease = Lease(
        project_id=data.project_id,
        request_id=data.request_id,
        run_id=data.run_id,
        attempt_id=data.attempt_id,
        generation=data.generation,
        policy_epoch=data.policy_epoch,
        expires_at=attempt.lease_expires_at,
    )
    return case, first, second, lease


def test_unknown_usage_blocks_second_attempt(engine, db, model_case):  # noqa: F811
    case, _, second, lease = changed(engine, model_case, partial=True)
    with engine.begin() as conn:
        reservation = conn.execute(
            select(t.reservation).where(t.reservation.c.attempt_id == lease.attempt_id)
        ).one()
        conn.execute(
            update(t.budget_fund)
            .where(t.budget_fund.c.scope == "request", t.budget_fund.c.scope_key == case[1])
            .values(limit_tokens=reservation.reserved_tokens)
        )
        result = claim(conn, case[0], case[2].id, "worker", policy=policy())
        assert result == NotClaimed(reason="budget")
        assert conn.scalar(select(t.request.c.blocked_reason).where(t.request.c.id == case[1])) == "budget"
        assert (
            conn.scalar(select(func.count()).select_from(t.attempt).where(t.attempt.c.account_id == second))
            == 0
        )


def test_late_result_refused_and_receipt_settled_once(engine, db, model_case, tmp_path):  # noqa: F811
    case, _, second, lease = changed(engine, model_case, partial=True)
    (tmp_path / "requirements").write_text("late output")
    scope = ArtifactScope(
        output_dir=tmp_path,
        project_id=case[0],
        request_id=case[1],
        stage_run_id=case[2].id,
        attempt_id=lease.attempt_id,
        task_id=None,
        kind="requirements",
        base_sha="a" * 40,
        head_sha=None,
        snapshot_id="snapshot",
    )
    artifact = prepare(BlobStore(tmp_path / "store"), scope, Path("requirements"), "worker")
    with engine.begin() as conn:
        claimed = claim(conn, case[0], case[2].id, "worker", policy=policy())
        assert isinstance(claimed, Lease)
        assert (
            conn.scalar(select(t.attempt.c.account_id).where(t.attempt.c.id == claimed.attempt_id)) == second
        )
        with pytest.raises(LeaseLost):
            accept(conn, lease, (artifact,), registry=REGISTRY)
        assert (
            conn.scalar(
                select(func.count())
                .select_from(t.artifact)
                .where(t.artifact.c.attempt_id == lease.attempt_id)
            )
            == 0
        )
    receipt = UsageRecord(
        provider="anthropic",
        adapter_namespace="fake",
        adapter_call_key=lease.attempt_id,
        input_total=100,
        output_total=16,
    )
    with engine.begin() as conn:
        reservation = conn.execute(
            select(t.reservation).where(t.reservation.c.attempt_id == lease.attempt_id)
        ).one()
        settle(conn, case[0], reservation.id, (receipt,), final=True)
        funds = conn.execute(select(t.budget_fund).order_by(t.budget_fund.c.id)).all()
        settle(conn, case[0], reservation.id, (receipt,), final=True)
        assert conn.execute(select(t.budget_fund).order_by(t.budget_fund.c.id)).all() == funds
        assert (
            conn.scalar(
                select(func.count())
                .select_from(t.usage_record)
                .where(t.usage_record.c.attempt_id == lease.attempt_id)
            )
            == 1
        )


def test_cancel_between_change_and_claim(engine, db, model_case, client, signed_in, member_project):  # noqa: F811
    project = member_project("cancel-change")
    case, _, second, _ = changed(engine, model_case, project=project)
    assert control(client, signed_in, db, project, case[1], "cancel").status_code == 200
    with engine.begin() as conn:
        assert isinstance(claim(conn, project, case[2].id, "worker", policy=policy()), NotClaimed)
        assert (
            conn.scalar(select(func.count()).select_from(t.attempt).where(t.attempt.c.account_id == second))
            == 0
        )


def test_worker_dies_after_change_recovery_preserves_second_account(engine, db, model_case):  # noqa: F811
    case, _, second, lease = changed(engine, model_case)
    expired = ExpiredLease(
        **lease.model_dump(include={"project_id", "request_id", "run_id", "attempt_id", "generation"})
    )
    for _ in range(2):
        result = recover(
            engine,
            expired,
            lambda _: pytest.fail("finished attempt probed"),
            registry=REGISTRY,
            policy=policy(),
            now=lease.expires_at,
        )
        assert result.action == "nothing"
    with engine.begin() as conn:
        claimed = claim(conn, case[0], case[2].id, "new-worker", policy=policy())
        assert isinstance(claimed, Lease)
        assert (
            conn.scalar(select(t.attempt.c.account_id).where(t.attempt.c.id == claimed.attempt_id)) == second
        )


def child_claim(url, project, run_id, queue):
    engine = make_engine(url)
    try:
        with engine.begin() as conn:
            result = claim(conn, project, run_id, "new-process", policy=policy())
            queue.put(result.attempt_id if isinstance(result, Lease) else None)
    finally:
        engine.dispose()


def test_new_process_claims_second_account(engine, db, model_case, monkeypatch):  # noqa: F811
    case, _, second, _ = changed(engine, model_case)
    tests_root = str(Path(__file__).resolve().parents[1])
    monkeypatch.setattr(sys, "path", [tests_root, *sys.path])
    monkeypatch.setenv("PYTHONPATH", tests_root + os.pathsep + os.environ.get("PYTHONPATH", ""))
    ctx = multiprocessing.get_context("spawn")
    queue = ctx.Queue()
    process = ctx.Process(target=child_claim, args=(str(engine.url), case[0], case[2].id, queue))
    process.start()
    process.join(45)
    if process.is_alive():
        process.terminate()
        process.join(10)
    assert process.exitcode == 0
    attempt_id = queue.get(timeout=5)
    with engine.connect() as conn:
        assert conn.scalar(select(t.attempt.c.account_id).where(t.attempt.c.id == attempt_id)) == second
