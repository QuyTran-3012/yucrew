"""Quota của lượt mô phỏng không tạo lượt chạy lại."""

# ruff: noqa: F811
from datetime import UTC, datetime

from sqlalchemy import func, select, update

from aegisflow.contracts.entities import ErrorKind
from aegisflow.db import tables as t
from aegisflow.orchestration.claim import Lease, claim
from aegisflow.orchestration.commit import fail_attempt
from aegisflow.orchestration.policy import EnginePolicy
from tests.orchestration.conftest import REGISTRY
from tests.orchestration.test_claim_route import account, policy, profile
from tests.orchestration.test_quota_wait import Adapter, llm_seed, model_case, run  # noqa: F401


def test_simulated_quota_blocks_without_retry(db, task_run_seed):
    project, request, run, task, dependency = task_run_seed(db)
    task_run_seed.approve(db)
    db.execute(update(t.task).where(t.task.c.id == dependency).values(status="completed"))
    policy = EnginePolicy()
    lease = claim(db, project, run, "worker", policy=policy)
    assert isinstance(lease, Lease)
    db.execute(update(t.attempt).where(t.attempt.c.id == lease.attempt_id).values(cli=None))
    result = fail_attempt(db, lease, ErrorKind.QUOTA, registry=REGISTRY, policy=policy)
    assert result.action == "blocked"
    assert db.scalar(select(t.request.c.blocked_reason).where(t.request.c.id == request)) == "quota"
    assert db.scalar(select(t.stage_run.c.status).where(t.stage_run.c.id == run)) == "failed"
    assert db.scalar(select(t.task.c.status).where(t.task.c.id == task)) == "failed"
    assert db.scalar(select(func.count()).select_from(t.attempt).where(t.attempt.c.stage_run_id == run)) == 1
    assert db.scalar(select(func.count()).select_from(t.retry_grant)) == 0


def test_two_workers_claim_after_account_change_once(engine, db, model_case):  # noqa: F811
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from sqlalchemy import text

    profile(engine, "claude")
    case = model_case()
    with engine.begin() as conn:
        account(conn, position=1)
        second = account(conn, position=2)
    run(engine, case, Adapter(engine))
    barrier = Barrier(2, timeout=10)

    def attempt(_):
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '5s'"))
            barrier.wait()
            return claim(conn, case[0], case[2].id, "worker", policy=policy())

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = tuple(pool.map(attempt, range(2)))
    assert sum(isinstance(result, Lease) for result in results) == 1
    with engine.connect() as conn:
        attempts = conn.execute(select(t.attempt).where(t.attempt.c.stage_run_id == case[2].id)).all()
    assert len(attempts) == 2
    assert sum(row.account_id == second for row in attempts) == 1


def test_revoked_second_account_is_not_claimed(engine, db, model_case):  # noqa: F811
    from aegisflow.orchestration.claim import NotClaimed

    profile(engine, "claude")
    case = model_case()
    with engine.begin() as conn:
        account(conn, position=1)
        second = account(conn, position=2)
    run(engine, case, Adapter(engine))
    with engine.begin() as conn:
        conn.execute(
            update(t.runtime_account)
            .where(t.runtime_account.c.id == second)
            .values(status="revoked", revoked_at=datetime.now(UTC))
        )
        result = claim(conn, case[0], case[2].id, "worker", policy=policy())
        assert isinstance(result, NotClaimed)
        assert (
            conn.scalar(select(func.count()).select_from(t.attempt).where(t.attempt.c.account_id == second))
            == 0
        )


def test_quota_record_transaction_rolls_back_then_records_once(engine, db, model_case):  # noqa: F811
    from sqlalchemy import event
    from sqlalchemy.exc import SQLAlchemyError

    from aegisflow.orchestration.quota_outcome import record_outcome

    profile(engine, "claude")
    case = model_case()
    with engine.begin() as conn:
        account(conn, position=1)
        account(conn, position=2)
    adapter = Adapter(engine)

    def fail_after_insert(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("INSERT INTO ATTEMPT_QUOTA_OUTCOME"):
            raise SQLAlchemyError("injected")

    event.listen(engine, "after_cursor_execute", fail_after_insert)
    try:
        assert run(engine, case, adapter) == "recovery_required"
    finally:
        event.remove(engine, "after_cursor_execute", fail_after_insert)
    data = adapter.seen[0]
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.attempt_quota_outcome)) == 0
        assert conn.scalar(select(func.count()).select_from(t.retry_grant)) == 0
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
    record_outcome(engine, lease, "quota", "claude_rate_limit")
    record_outcome(engine, lease, "quota", "claude_rate_limit")
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.attempt_quota_outcome)) == 1


def test_owner_retry_keeps_cli_with_other_cli_available(
    engine, db, model_case, client, signed_in, member_project, bind_repository
):  # noqa: F811
    from aegisflow.orchestration.relay import relay
    from tests.api.test_controls import control

    profile(engine, "claude")
    profile(engine, "codex")
    project = member_project("owner-retry")
    bind_repository(project)
    case = model_case(project=project)
    with engine.begin() as conn:
        account(conn, position=1)
        second = account(conn, position=2)
        account(conn, "codex")

    class FailedAdapter(Adapter):
        def run(self, stage_input, output_dir, stop):
            result = super().run(stage_input, output_dir, stop)
            if len(self.seen) == 2:
                return result.model_copy(update={"error_kind": ErrorKind.SANDBOX_VIOLATION, "refusal": None})
            return result

    adapter = FailedAdapter(engine)
    run(engine, case, adapter)
    run(engine, case, adapter)
    with engine.connect() as conn:
        assert conn.scalar(select(t.stage_run.c.status).where(t.stage_run.c.id == case[2].id)) == "failed"
        assert conn.scalar(select(t.request.c.status).where(t.request.c.id == case[1])) in (
            "failed",
            "blocked",
        )
    assert control(client, signed_in, db, project, case[1], "retry").status_code == 200
    relay(engine, REGISTRY)
    relay(engine, REGISTRY)
    with engine.begin() as conn:
        new_run = conn.execute(
            select(t.stage_run).where(t.stage_run.c.request_id == case[1], t.stage_run.c.status == "queued")
        ).one()
        lease = claim(conn, project, new_run.id, "worker", policy=policy())
        assert isinstance(lease, Lease)
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.id == lease.attempt_id)).one()
        assert (attempt.cli, attempt.account_id) == ("claude", second)
