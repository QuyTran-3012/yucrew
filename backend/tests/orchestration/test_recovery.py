from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from sqlalchemy import event, insert, select, text, update

from aegisflow.db import tables as t
from aegisflow.orchestration import recovery as r
from aegisflow.orchestration.claim import heartbeat
from aegisflow.orchestration.commit import LeaseLost, accept
from aegisflow.orchestration.policy import EnginePolicy
from tests.orchestration.conftest import REGISTRY
from tests.orchestration.test_commit import outputs

pytestmark = pytest.mark.usefixtures("manager_fix_off")

POLICY = EnginePolicy()
CLEAR = r.Observations(process="stopped", external="clear")


def expired(case):
    return r.ExpiredLease(
        **case.lease.model_dump(include={"project_id", "request_id", "run_id", "attempt_id", "generation"})
    )


def recover(engine, case, observe=lambda _: CLEAR):
    return r.recover(
        engine, expired(case), observe, registry=REGISTRY, policy=POLICY, now=case.lease.expires_at
    )


def rows(conn, table, case):
    return conn.execute(select(table).where(table.c.project_id == case.p)).all()


def operation(conn, case, status="intended", id_="op"):
    conn.execute(
        insert(t.external_operation).values(
            project_id=case.p, request_id=case.r, id=id_, kind=id_, status=status
        )
    )


def test_scan_boundary_order_limit_and_unfinished(engine, commit_case):
    first, second = commit_case(), commit_case()
    at = first.lease.expires_at
    with engine.begin() as conn:
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.id == second.lease.attempt_id)
            .values(lease_expires_at=at + timedelta(seconds=1))
        )
        assert r.scan_expired(conn, now=at - timedelta(microseconds=1)) == ()
        assert r.scan_expired(conn, now=at, limit=1) == (expired(first),)
        assert r.fence_expired(conn, expired(first), now=at)
        assert r.scan_expired(conn, now=at + timedelta(seconds=1), limit=1) == (expired(first),)
    recover(engine, first)
    with engine.connect() as conn:
        assert r.scan_expired(conn, now=at + timedelta(seconds=1)) == (expired(second),)


def test_recovery_atomic_replay_event_and_generation(engine, commit_case):
    case = commit_case()
    tables = (
        t.recovery_step,
        t.event,
        t.outbox,
        t.retry_grant,
        t.request,
        t.attempt,
        t.stage_run,
        t.manager_decision,
        t.stream_counter,
    )
    assert recover(engine, case).action == "requeued"
    with engine.connect() as conn:
        before = tuple(tuple(rows(conn, table, case)) for table in tables)
        attempt = next(a for a in rows(conn, t.attempt, case) if a.id == case.lease.attempt_id)
        run = next(a for a in rows(conn, t.stage_run, case) if a.id == case.run)
        assert not attempt.holds_write and attempt.error_kind == "crash"
        assert attempt.ended_at == case.lease.expires_at
        assert attempt.outcome == "failed"
        assert run.status == "queued" and run.not_before == case.lease.expires_at + timedelta(seconds=5)
        assert rows(conn, t.outbox, case)[0].payload["generation"] == 2
        assert {s.step: s.result for s in rows(conn, t.recovery_step, case)} == {
            "fenced": {"generation": 2},
            "process": {"status": "stopped"},
            "external": {"status": "clear"},
            "decided": {"action": "requeued", "reason": "crash"},
        }
        recovered = [e for e in rows(conn, t.event, case) if e.type == "attempt.recovered"]
        assert len(recovered) == 1
        assert recovered[0].payload == dict(
            actor="worker",
            at=case.lease.expires_at.isoformat(),
            requestId=case.r,
            runId=case.run,
            attemptId=case.lease.attempt_id,
            action="requeued",
            reason="crash",
        )
    decision = recover(engine, case, lambda _: pytest.fail("replay observed again"))
    assert decision.action == "nothing" and decision.reason == "crash"
    with engine.connect() as conn:
        assert tuple(tuple(rows(conn, table, case)) for table in tables) == before
        assert not r.fence_expired(conn, expired(case), now=case.lease.expires_at)


def test_crash_resume_observe_outside_transaction_and_old_accept_refused(
    engine, commit_case, active_transactions
):
    case = commit_case()
    prepared = outputs(case)

    def observe(_):
        assert not active_transactions
        with engine.begin() as conn:
            with pytest.raises(LeaseLost):
                accept(conn, case.lease, prepared, registry=REGISTRY, now=case.at)
            assert next(x for x in rows(conn, t.stage_run, case) if x.id == case.run).status == "running"
        raise RuntimeError("probe interrupted")

    with pytest.raises(RuntimeError, match="probe interrupted"):
        recover(engine, case, observe)
    with engine.begin() as conn:
        assert r.fence_expired(conn, expired(case), now=case.lease.expires_at)
        assert {s.step for s in rows(conn, t.recovery_step, case)} == {"fenced"}
    assert recover(engine, case).action == "requeued"


@pytest.mark.parametrize(
    "process,external,pending",
    [
        ("running", "clear", None),
        ("unknown", "clear", None),
        ("stopped", "unknown", None),
        ("stopped", "clear", "intended"),
        ("stopped", "clear", "unknown"),
    ],
)
def test_uncertainty_blocks(engine, commit_case, process, external, pending):
    case = commit_case()
    with engine.begin() as conn:
        if pending:
            operation(conn, case, pending)
    result = recover(engine, case, lambda _: r.Observations(process=process, external=external))
    assert result.action == "blocked" and result.reason == "reconciliation_required"
    with engine.connect() as conn:
        assert rows(conn, t.request, case)[0].blocked_reason == "reconciliation_required"
        assert not rows(conn, t.outbox, case)
        assert {s.step for s in rows(conn, t.recovery_step, case)} == {
            "fenced",
            "process",
            "external",
            "decided",
        }


@pytest.mark.parametrize("status", ["cancelled", "failed", "blocked", "merged", "paused", "running"])
def test_terminal_paused_and_retry_limit(engine, commit_case, status):
    case = commit_case("verify")
    with engine.begin() as conn:
        conn.execute(
            update(t.request)
            .where(t.request.c.id == case.r)
            .values(status=status, extra_attempts=4 if status == "running" else 0)
        )
    result = recover(engine, case)
    assert result.action == ("requeued" if status == "paused" else "finished")
    with engine.connect() as conn:
        assert rows(conn, t.request, case)[0].status == ("failed" if status == "running" else status)
        assert len(rows(conn, t.outbox, case)) == int(status == "paused")
        assert len(rows(conn, t.recovery_step, case)) == 4
        if status == "running":
            assert result.reason == "retry_limit"
            assert rows(conn, t.task, case)[0].status == "failed"


def test_unexpired_ended_and_wrong_identity(engine, commit_case):
    case = commit_case()
    with engine.begin() as conn:
        assert not r.fence_expired(conn, expired(case), now=case.at)
        assert not r.fence_expired(
            conn, expired(case).model_copy(update={"generation": 9}), now=case.lease.expires_at
        )
        assert not rows(conn, t.recovery_step, case)
    assert (
        r.recover(
            engine, expired(case), lambda _: CLEAR, registry=REGISTRY, policy=POLICY, now=case.at
        ).action
        == "nothing"
    )
    with engine.begin() as conn:
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.id == case.lease.attempt_id)
            .values(holds_write=False, ended_at=case.at)
        )
        assert not r.fence_expired(conn, expired(case), now=case.lease.expires_at)


@pytest.mark.parametrize("mode", ["recover", "heartbeat", "accept"])
def test_races_twenty_rounds(engine, commit_case, mode):
    for _ in range(20):
        case = commit_case()
        prepared = outputs(case) if mode == "accept" else None
        barrier = Barrier(2, timeout=10)
        with engine.begin() as conn:
            conn.execute(
                update(t.attempt).where(t.attempt.c.id == case.lease.attempt_id).values(worker_id="old")
            )

        def race(index, case=case, barrier=barrier, prepared=prepared):
            if mode == "recover":
                with engine.connect() as conn:
                    conn.execute(text("SELECT 1"))
                    barrier.wait()
                return recover(engine, case).action
            with engine.begin() as conn:
                conn.execute(text("SET LOCAL lock_timeout = '5s'"))
                barrier.wait()
                if index == 0:
                    return r.fence_expired(conn, expired(case), now=case.lease.expires_at)
                if mode == "heartbeat":
                    return (
                        heartbeat(
                            conn,
                            case.lease,
                            "old",
                            policy=POLICY,
                            now=case.lease.expires_at - timedelta(seconds=1),
                        )
                        is not None
                    )
                assert prepared is not None
                try:
                    accept(conn, case.lease, prepared, registry=REGISTRY, now=case.at)
                    return True
                except LeaseLost:
                    return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(race, (0, 1)))
        if mode == "recover":
            assert sorted(results) == ["nothing", "requeued"]
            with engine.connect() as conn:
                assert len(rows(conn, t.retry_grant, case)) == len(rows(conn, t.outbox, case)) == 1
                assert len([s for s in rows(conn, t.recovery_step, case) if s.step == "decided"]) == 1
                assert len([e for e in rows(conn, t.event, case) if e.type == "attempt.recovered"]) == 1
        else:
            assert sorted(results, key=str) == [False, True]


def test_reconcile_outside_transaction_errors_unknown_and_concurrent_settlement(
    engine, commit_case, active_transactions
):
    case = commit_case()
    with engine.begin() as conn:
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.id == case.lease.attempt_id)
            .values(ended_at=case.at, holds_write=False)
        )
        for id_ in ("confirmed", "failed", "unknown", "error", "concurrent"):
            operation(conn, case, "unknown", id_)

    def lookup(op):
        assert not active_transactions
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '1s'"))
            conn.execute(
                select(t.external_operation).where(t.external_operation.c.id == op.id).with_for_update()
            )
            if op.id == "concurrent":
                conn.execute(
                    update(t.external_operation)
                    .where(t.external_operation.c.id == op.id)
                    .values(status="failed", receipt={"winner": True}, settled_at=case.at)
                )
        if op.id == "error":
            raise RuntimeError("lookup failed")
        return (op.id if op.id in ("confirmed", "failed") else "unknown", {"receipt": True})

    assert r.reconcile_operations(engine, lookup, now=case.at) == 2
    with engine.connect() as conn:
        ops = {o.id: o for o in rows(conn, t.external_operation, case)}
        for name in ("confirmed", "failed"):
            assert ops[name].status == name and ops[name].settled_at == case.at
            assert ops[name].receipt == {"receipt": True}
        assert ops["unknown"].status == "unknown" and ops["unknown"].settled_at is None
        assert ops["unknown"].receipt == {"receipt": True}
        assert ops["error"].receipt is None and ops["error"].settled_at is None
        assert ops["error"].status == "unknown"
        assert ops["concurrent"].receipt == {"winner": True}


def test_decision_rollback_then_resume(engine, commit_case, monkeypatch):
    case = commit_case()
    original = r.append_event

    def crash(*args, **kwargs):
        raise RuntimeError("decision interrupted")

    monkeypatch.setattr(r, "append_event", crash)
    with pytest.raises(RuntimeError, match="decision interrupted"):
        recover(engine, case)
    with engine.connect() as conn:
        assert {s.step for s in rows(conn, t.recovery_step, case)} == {"fenced"}
        assert not rows(conn, t.retry_grant, case) and not rows(conn, t.outbox, case)
        assert next(x for x in rows(conn, t.stage_run, case) if x.id == case.run).status == "running"
        assert rows(conn, t.request, case)[0].extra_attempts == 0
    monkeypatch.setattr(r, "append_event", original)
    assert recover(engine, case).action == "requeued"


def test_scan_no_locks_explain_and_clock_after_lock(engine, commit_case, record_property):
    case = commit_case()
    captured = []

    def capture(conn, cursor, statement, parameters, context, many):
        captured.append((statement, parameters))

    event.listen(engine, "before_cursor_execute", capture)
    try:
        with engine.begin() as conn:
            assert r.scan_expired(conn, now=case.lease.expires_at) == (expired(case),)
            statement, parameters = captured[-1]
            plan = conn.exec_driver_sql(
                "EXPLAIN (ANALYZE, FORMAT JSON) " + statement, parameters
            ).scalar_one()
            record_property("scan-explain-analyze", plan)
            assert "LockRows" not in str(plan)
            with engine.begin() as other:
                other.execute(text("SET LOCAL lock_timeout = '1s'"))
                other.execute(
                    update(t.attempt).where(t.attempt.c.id == case.lease.attempt_id).values(worker_id="old")
                )
        captured.clear()
        with engine.begin() as conn:
            r.fence_expired(conn, expired(case))
        statements = [s for s, _ in captured]
        clock = next(i for i, s in enumerate(statements) if "clock_timestamp()" in s)
        for table in ("request", "task", "stage_run", "attempt"):
            assert any("FOR UPDATE" in s and f"FROM {table}" in s for s in statements[:clock])
    finally:
        event.remove(engine, "before_cursor_execute", capture)


@pytest.mark.parametrize("status", ["confirmed", "failed"])
def test_settled_and_other_request_operations_do_not_block(engine, commit_case, status):
    case, other = commit_case(), commit_case()
    with engine.begin() as conn:
        operation(conn, case, status)
        operation(conn, other, "intended", "other")
    assert recover(engine, case).action == "requeued"


def test_next_claim_generation_and_temporary_limit_survive_recovery(engine, commit_case):
    from aegisflow.orchestration.claim import Lease, claim

    case = commit_case()
    assert recover(engine, case).action == "requeued"
    with engine.begin() as conn:
        lease = claim(
            conn, case.p, case.run, "new", policy=POLICY, now=case.lease.expires_at + timedelta(seconds=5)
        )
    assert isinstance(lease, Lease) and lease.generation == 2
    next_expired = r.ExpiredLease(
        **lease.model_dump(include={"project_id", "request_id", "run_id", "attempt_id", "generation"})
    )
    result = r.recover(
        engine, next_expired, lambda _: CLEAR, registry=REGISTRY, policy=POLICY, now=lease.expires_at
    )
    assert result.action == "finished" and result.reason == "retry_limit"
    with engine.connect() as conn:
        assert len(rows(conn, t.retry_grant, case)) == len(rows(conn, t.outbox, case)) == 1
        assert rows(conn, t.request, case)[0].status == "failed"


def test_worker_now_interruption_requeues_and_consumes_temporary_retry(engine, commit_case):
    from aegisflow.ops import store
    from aegisflow.orchestration.claim import Lease, claim

    case = commit_case()
    with engine.begin() as conn:
        store.ask(conn, "worker-now", "restart", "worker", "now", {}, "now", "owner", case.lease.expires_at)
        assert store.take_oldest(conn, case.lease.expires_at, 1)["id"] == "worker-now"
        store.finish(conn, "worker-now", "done", None, None, case.lease.expires_at)
    assert recover(engine, case).action == "requeued"
    with engine.begin() as conn:
        run = next(row for row in rows(conn, t.stage_run, case) if row.id == case.run)
        assert run.status == "queued"
        assert len(rows(conn, t.retry_grant, case)) == 1
        lease = claim(
            conn, case.p, case.run, "new", policy=POLICY, now=case.lease.expires_at + timedelta(seconds=5)
        )
        assert isinstance(lease, Lease)


@pytest.mark.parametrize("process,reason", [("stopped", "crash"), ("unknown", "reconciliation_required")])
def test_settled_operation_lets_the_owner_retry_only_when_the_process_stopped(
    engine, commit_case, process, reason
):
    case = commit_case()
    with engine.begin() as conn:
        operation(conn, case, "unknown", "first")
        operation(conn, case, "unknown", "second")
    recover(engine, case, lambda _: r.Observations(process=process, external="clear"))

    def answer(done):
        return lambda op: ("confirmed" if op.id in done else "unknown", None)

    assert r.reconcile_operations(engine, answer({"first"}), now=case.at) == 1
    with engine.connect() as conn:
        assert rows(conn, t.request, case)[0].blocked_reason == "reconciliation_required"
    assert r.reconcile_operations(engine, answer({"second"}), now=case.at) == 1
    with engine.connect() as conn:
        row = rows(conn, t.request, case)[0]
        assert (row.status, row.blocked_reason) == ("blocked", reason)


def test_runtime_probe_missing_row_never_calls_docker(engine, commit_case):
    from unittest.mock import Mock

    from aegisflow.runtime.observe import runtime_probe

    case = commit_case()
    docker = Mock()
    assert runtime_probe(engine, docker)(expired(case)) == CLEAR
    docker.assert_not_called()
    docker.run.assert_not_called()


def test_runtime_unknown_then_confirmed_releases_request(engine, commit_case, monkeypatch):
    from aegisflow.runtime import observe
    from aegisflow.runtime.docker import Docker
    from aegisflow.runtime.process import ExtinctionReceipt

    case = commit_case()
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_profile).values(
                id="probe-profile", cli="x", cli_version="1", os="linux", backend="x", binary_sha256="a" * 64
            )
        )
        conn.execute(
            insert(t.runtime_attempt).values(
                project_id=case.p,
                attempt_id=case.lease.attempt_id,
                profile_id="probe-profile",
                container_name="probe",
            )
        )
    monkeypatch.setattr(
        observe, "terminate", lambda *_: ExtinctionReceipt(extinction="unknown", survivors=0, exit_code=None)
    )
    assert recover(engine, case, observe.runtime_probe(engine, Docker("test"))).action == "blocked"
    with engine.connect() as conn:
        assert rows(conn, t.request, case)[0].blocked_reason == "reconciliation_required"
    assert observe.retry_unknown(engine, Docker("test")) == 0
    monkeypatch.setattr(
        observe,
        "terminate",
        lambda *_: ExtinctionReceipt(extinction="confirmed", survivors=0, exit_code=None),
    )
    assert observe.retry_unknown(engine, Docker("test")) == 1
    with engine.connect() as conn:
        assert rows(conn, t.request, case)[0].blocked_reason == "crash"
        assert rows(conn, t.runtime_attempt, case)[0].closed_at is not None


def test_reconcile_does_not_lookup_operation_while_attempt_running(engine, commit_case):
    case = commit_case()
    with engine.begin() as conn:
        operation(conn, case)
    called = []
    assert r.reconcile_operations(engine, lambda op: called.append(op.id) or ("confirmed", None)) == 0
    assert called == []
    with engine.connect() as conn:
        assert (
            conn.execute(
                select(t.external_operation.c.status).where(t.external_operation.c.id == "op")
            ).scalar_one()
            == "intended"
        )


def test_reconcile_leaves_close_pr_for_close_cycle(engine, commit_case):
    case = commit_case()
    with engine.begin() as conn:
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.id == case.lease.attempt_id)
            .values(ended_at=case.at, holds_write=False)
        )
        operation(conn, case, "unknown", "close_pr")
    called = []
    assert r.reconcile_operations(engine, lambda op: called.append(op.id) or ("confirmed", None)) == 0
    assert called == []
    with engine.connect() as conn:
        assert (
            conn.scalar(select(t.external_operation.c.status).where(t.external_operation.c.id == "close_pr"))
            == "unknown"
        )
