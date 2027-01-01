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
from tests.context.test_agent_versions import product as product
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


@pytest.mark.parametrize(
    "process,expected", [("stopped", ("running", None)), ("unknown", ("blocked", "reconciliation_required"))]
)
def test_settled_operation_releases_only_when_the_process_stopped(engine, commit_case, process, expected):
    case = commit_case()
    with engine.begin() as conn:
        operation(conn, case, "unknown", "first")
        operation(conn, case, "unknown", "second")
    recover(engine, case, lambda _: r.Observations(process=process, external="clear"))

    def answer(done):
        return lambda op: ("confirmed" if op.id in done else "unknown", None)

    assert (
        r.reconcile_operations(engine, answer({"first"}), registry=REGISTRY, policy=POLICY, now=case.at) == 1
    )
    with engine.connect() as conn:
        assert rows(conn, t.request, case)[0].blocked_reason == "reconciliation_required"
    assert (
        r.reconcile_operations(engine, answer({"second"}), registry=REGISTRY, policy=POLICY, now=case.at) == 1
    )
    with engine.connect() as conn:
        row = rows(conn, t.request, case)[0]
        assert (row.status, row.blocked_reason) == expected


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
    assert observe.retry_unknown(engine, Docker("test"), registry=REGISTRY, policy=POLICY) == 0
    monkeypatch.setattr(
        observe,
        "terminate",
        lambda *_: ExtinctionReceipt(extinction="confirmed", survivors=0, exit_code=None),
    )
    assert observe.retry_unknown(engine, Docker("test"), registry=REGISTRY, policy=POLICY) == 1
    with engine.connect() as conn:
        assert rows(conn, t.request, case)[0].status == "running"
        assert next(run for run in rows(conn, t.stage_run, case) if run.id == case.run).status == "queued"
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


def test_reconciled_release_is_idempotent_and_respects_temporary_limit(engine, commit_case):
    from aegisflow.orchestration.claim import Lease, claim

    case = commit_case()
    with engine.begin() as conn:
        operation(conn, case, "unknown")
    assert recover(engine, case).action == "blocked"
    assert (
        r.reconcile_operations(
            engine, lambda _: ("confirmed", None), registry=REGISTRY, policy=POLICY, now=case.at
        )
        == 1
    )
    assert (
        r.reconcile_operations(
            engine, lambda _: ("confirmed", None), registry=REGISTRY, policy=POLICY, now=case.at
        )
        == 0
    )
    with engine.begin() as conn:
        assert len(rows(conn, t.retry_grant, case)) == 1
        lease = claim(conn, case.p, case.run, "new", policy=POLICY, now=case.at + timedelta(seconds=10))
    assert isinstance(lease, Lease)
    next_expired = r.ExpiredLease(
        **lease.model_dump(include={"project_id", "request_id", "run_id", "attempt_id", "generation"})
    )
    result = r.recover(
        engine, next_expired, lambda _: CLEAR, registry=REGISTRY, policy=POLICY, now=lease.expires_at
    )
    assert result.reason == "retry_limit"


def test_reconciled_claim_time_block_spends_no_grant(engine, commit_case):
    case = commit_case()
    with engine.begin() as conn:
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == case.run).values(status="queued"))
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.id == case.lease.attempt_id)
            .values(ended_at=case.at, holds_write=False, error_kind=None)
        )
        conn.execute(
            update(t.request)
            .where(t.request.c.id == case.r)
            .values(status="blocked", previous_status="running", blocked_reason="reconciliation_required")
        )
        operation(conn, case, "unknown")
        attempt_count = len(rows(conn, t.attempt, case))
    assert (
        r.reconcile_operations(
            engine, lambda _: ("confirmed", None), registry=REGISTRY, policy=POLICY, now=case.at
        )
        == 1
    )
    with engine.connect() as conn:
        assert rows(conn, t.request, case)[0].status == "running"
        assert next(run for run in rows(conn, t.stage_run, case) if run.id == case.run).status == "queued"
        assert not rows(conn, t.retry_grant, case)
        assert len(rows(conn, t.attempt, case)) == attempt_count


def test_claim_after_release_refuses_new_unconfirmed_runtime(engine, commit_case):
    from aegisflow.orchestration.claim import NotClaimed, claim

    case = commit_case()
    with engine.begin() as conn:
        operation(conn, case, "unknown")
    assert recover(engine, case).action == "blocked"
    assert (
        r.reconcile_operations(
            engine, lambda _: ("confirmed", None), registry=REGISTRY, policy=POLICY, now=case.at
        )
        == 1
    )
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_profile).values(
                id="new-unconfirmed",
                cli="x",
                cli_version="1",
                os="linux",
                backend="x",
                binary_sha256="a" * 64,
            )
        )
        conn.execute(
            insert(t.runtime_attempt).values(
                project_id=case.p,
                attempt_id=case.lease.attempt_id,
                profile_id="new-unconfirmed",
                container_name="new-unconfirmed",
            )
        )
        before = len(rows(conn, t.attempt, case))
        result = claim(conn, case.p, case.run, "new", policy=POLICY, now=case.at + timedelta(seconds=60))
        assert isinstance(result, NotClaimed) and result.reason == "reconciliation_required"
        assert len(rows(conn, t.attempt, case)) == before


def test_reconciled_release_two_connections_once(engine, commit_case):
    case = commit_case()
    with engine.begin() as conn:
        operation(conn, case, "unknown")
    assert recover(engine, case).action == "blocked"
    with engine.begin() as conn:
        conn.execute(
            update(t.external_operation)
            .where(t.external_operation.c.project_id == case.p)
            .values(status="confirmed")
        )
    barrier = Barrier(2)

    def run_release():
        barrier.wait()
        with engine.begin() as conn:
            r._release(conn, case.p, case.r, prepared=(None, REGISTRY), policy=POLICY, now=case.at)

    with ThreadPoolExecutor(max_workers=2) as pool:
        tuple(pool.map(lambda _: run_release(), range(2)))
    with engine.connect() as conn:
        assert len(rows(conn, t.retry_grant, case)) == 1
        assert len([d for d in rows(conn, t.manager_decision, case) if d.rule == "reconciled"]) == 1
        assert len([e for e in rows(conn, t.event, case) if e.type == "request.reconciled"]) == 1


def test_release_chooses_newest_run_over_older_cancelled(engine, commit_case):
    case = commit_case()
    with engine.begin() as conn:
        current = next(row for row in rows(conn, t.stage_run, case) if row.id == case.run)
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == case.run).values(run_no=2))
        old = dict(current._mapping)
        old.update(id="older-cancelled", run_no=1, revision=100, status="cancelled")
        old.pop("seq")
        conn.execute(insert(t.stage_run).values(**old))
        operation(conn, case, "unknown")
    assert recover(engine, case).action == "blocked"
    assert (
        r.reconcile_operations(
            engine, lambda _: ("confirmed", None), registry=REGISTRY, policy=POLICY, now=case.at
        )
        == 1
    )
    with engine.connect() as conn:
        runs = {row.id: row for row in rows(conn, t.stage_run, case)}
        assert runs[case.run].status == "queued"
        assert runs["older-cancelled"].status == "cancelled"
        assert rows(conn, t.retry_grant, case)[0].stage_run_id == case.run


@pytest.mark.parametrize("scope", ["project", "request", "step", "status"])
def test_release_selects_only_the_current_run(engine, commit_case, make_request, scope):
    case, other = commit_case(), commit_case()
    if scope == "project":
        other_request = make_request(other.p, id=case.r)
    elif scope == "request":
        other_request = make_request(case.p)
    else:
        other_request = case.r
    with engine.begin() as conn:
        operation(conn, case, "unknown")
    assert recover(engine, case).action == "blocked"
    with engine.begin() as conn:
        conn.execute(
            update(t.external_operation)
            .where(t.external_operation.c.project_id == case.p)
            .values(status="confirmed")
        )
        current = next(row for row in rows(conn, t.stage_run, case) if row.id == case.run)
        values = dict(current._mapping)
        values.pop("seq")
        values.update(
            id="distractor",
            request_id=other_request,
            run_no=99,
            project_id=other.p if scope == "project" else case.p,
            status="failed" if scope == "status" else "cancelled",
            step_index=current.step_index + 1 if scope == "step" else current.step_index,
        )
        conn.execute(insert(t.stage_run).values(**values))
        assert r._release(conn, case.p, case.r, prepared=(None, REGISTRY), policy=POLICY, now=case.at)
        assert next(row for row in rows(conn, t.stage_run, case) if row.id == case.run).status == "queued"
        assert rows(conn, t.retry_grant, case)[0].stage_run_id == case.run


@pytest.mark.parametrize("scope", ["generation", "project", "run"])
def test_release_selects_only_the_latest_attempt(engine, commit_case, make_request, scope):
    case, other = commit_case(), commit_case()
    if scope == "project":
        other_request = make_request(other.p, id=case.r)
    elif scope == "run":
        other_request = make_request(case.p)
    else:
        other_request = case.r
    with engine.begin() as conn:
        if scope == "generation":
            original = next(row for row in rows(conn, t.attempt, case) if row.id == case.lease.attempt_id)
            conn.execute(
                t.attempt.delete().where(
                    t.attempt.c.project_id == case.p, t.attempt.c.id == case.lease.attempt_id
                )
            )
            conn.execute(
                insert(t.attempt).values(
                    project_id=case.p,
                    request_id=case.r,
                    stage_run_id=case.run,
                    id="distractor-attempt",
                    generation=0,
                    policy_epoch=0,
                    ended_at=case.at,
                    outcome="failed",
                )
            )
            conn.execute(insert(t.attempt).values(**dict(original._mapping)))
        operation(conn, case, "unknown")
    assert recover(engine, case).action == "blocked"
    with engine.begin() as conn:
        conn.execute(
            update(t.external_operation)
            .where(t.external_operation.c.project_id == case.p)
            .values(status="confirmed")
        )
        if scope != "generation":
            project = other.p if scope == "project" else case.p
            run = case.run if scope == "project" else "distractor-run"
            conn.execute(
                insert(t.stage_run).values(
                    project_id=project,
                    request_id=other_request,
                    id=run,
                    stage_id=REGISTRY.workflows["feature"].planning[0],
                    scope="request",
                    status="cancelled",
                    revision=1,
                )
            )
            conn.execute(
                insert(t.attempt).values(
                    project_id=project,
                    request_id=other_request,
                    stage_run_id=run,
                    id="distractor-attempt",
                    generation=99,
                    policy_epoch=0,
                    ended_at=case.at,
                    outcome="failed",
                )
            )
        statements = []

        def capture(_conn, _cursor, statement, _parameters, _context, _executemany):
            statements.append(statement)

        event.listen(engine, "before_cursor_execute", capture)
        try:
            assert r._release(conn, case.p, case.r, prepared=(None, REGISTRY), policy=POLICY, now=case.at)
        finally:
            event.remove(engine, "before_cursor_execute", capture)
        if scope == "generation":
            assert any("ORDER BY attempt.generation DESC" in statement for statement in statements)
        assert next(row for row in rows(conn, t.stage_run, case) if row.id == case.run).status == "queued"
        assert rows(conn, t.retry_grant, case)[0].stage_run_id == case.run


def test_confirmed_release_without_policy_falls_back_to_crash(engine, commit_case):
    case = commit_case()
    with engine.begin() as conn:
        operation(conn, case, "unknown")
    assert recover(engine, case).action == "blocked"
    assert r.reconcile_operations(engine, lambda _: ("confirmed", None), now=case.at) == 1
    with engine.connect() as conn:
        row = rows(conn, t.request, case)[0]
        assert (row.status, row.blocked_reason) == ("blocked", "crash")


def test_confirmed_before_release_is_recovered_on_next_scan(engine, commit_case):
    case = commit_case()
    with engine.begin() as conn:
        operation(conn, case, "unknown")
    assert recover(engine, case).action == "blocked"
    with engine.begin() as conn:
        conn.execute(
            update(t.external_operation).where(t.external_operation.c.id == "op").values(status="confirmed")
        )
    assert r.release_waiting(engine, registry=REGISTRY, policy=POLICY, now=case.at) == 1
    assert r.release_waiting(engine, registry=REGISTRY, policy=POLICY, now=case.at) == 0
    with engine.connect() as conn:
        assert rows(conn, t.request, case)[0].status == "running"
        assert len(rows(conn, t.retry_grant, case)) == 1


@pytest.mark.parametrize(
    "kind", ["paused", "other_reason", "pending", "alive", "runtime_open", "runtime_unknown"]
)
def test_waiting_scan_excludes_ineligible_requests(engine, commit_case, monkeypatch, kind):
    case = commit_case()
    with engine.begin() as conn:
        operation(conn, case, "unknown")
    observed = r.Observations(process="unknown", external="clear") if kind == "alive" else CLEAR
    assert recover(engine, case, lambda _: observed).action == "blocked"
    with engine.begin() as conn:
        if kind != "pending":
            conn.execute(
                update(t.external_operation)
                .where(t.external_operation.c.project_id == case.p)
                .values(status="confirmed")
            )
        if kind == "paused":
            conn.execute(update(t.request).where(t.request.c.id == case.r).values(status="paused"))
        elif kind == "other_reason":
            conn.execute(update(t.request).where(t.request.c.id == case.r).values(blocked_reason="quota"))
        elif kind in ("runtime_open", "runtime_unknown"):
            conn.execute(
                insert(t.runtime_profile).values(
                    id="waiting-profile",
                    cli="x",
                    cli_version="1",
                    os="linux",
                    backend="x",
                    binary_sha256="a" * 64,
                )
            )
            conn.execute(
                insert(t.runtime_attempt).values(
                    project_id=case.p,
                    attempt_id=case.lease.attempt_id,
                    profile_id="waiting-profile",
                    container_name="waiting",
                    closed_at=None,
                    extinction="confirmed" if kind == "runtime_open" else "unknown",
                )
            )
    called = []
    original = r._release

    def record(*args, **kwargs):
        called.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(r, "_release", record)
    assert r.release_waiting(engine, registry=REGISTRY, policy=POLICY, now=case.at) == 0
    assert not called


def test_waiting_scan_limits_each_round(engine, commit_case, make_request):
    case = commit_case()
    with engine.begin() as conn:
        operation(conn, case, "unknown")
    assert recover(engine, case).action == "blocked"
    with engine.begin() as conn:
        conn.execute(
            update(t.external_operation)
            .where(t.external_operation.c.project_id == case.p)
            .values(status="confirmed")
        )
    for _ in range(50):
        make_request(case.p, status="blocked", blocked_reason="reconciliation_required")
    assert r.release_waiting(engine, registry=REGISTRY, policy=POLICY, now=case.at) == 50
    assert r.release_waiting(engine, registry=REGISTRY, policy=POLICY, now=case.at) == 1


@pytest.mark.parametrize("status", ["intended", "unknown", "confirmed", "failed"])
def test_unresolved_operation_status_and_scope(engine, commit_case, make_request, status):
    from aegisflow.orchestration.release import unresolved

    case, other = commit_case(), commit_case()
    same_project = make_request(case.p)
    same_id_other_project = make_request(other.p, id=case.r)
    with engine.begin() as conn:
        conn.execute(
            insert(t.external_operation).values(
                project_id=case.p, request_id=same_project, id="same-project", kind="test", status="unknown"
            )
        )
        conn.execute(
            insert(t.external_operation).values(
                project_id=other.p,
                request_id=same_id_other_project,
                id="other-project",
                kind="test",
                status="unknown",
            )
        )
        operation(conn, case, status)
        assert bool(conn.scalar(select(unresolved(case.p, case.r)))) == (status in ("intended", "unknown"))


@pytest.mark.parametrize(
    "step,status,expected",
    [("process", "unknown", True), ("process", "stopped", False), ("fenced", "unknown", False)],
)
def test_unresolved_process_step_and_result(engine, commit_case, step, status, expected):
    from aegisflow.orchestration.release import unresolved

    case = commit_case()
    with engine.begin() as conn:
        conn.execute(
            insert(t.recovery_step).values(
                project_id=case.p,
                attempt_id=case.lease.attempt_id,
                step=step,
                result={"status": status},
                at=case.at,
            )
        )
        assert bool(conn.scalar(select(unresolved(case.p, case.r)))) is expected


def test_unresolved_process_is_scoped_to_request_and_project(engine, commit_case, make_request):
    from aegisflow.orchestration.release import unresolved

    case, other = commit_case(), commit_case()
    same_project = make_request(case.p)
    same_id_other_project = make_request(other.p, id=case.r)
    with engine.begin() as conn:
        conn.execute(
            insert(t.stage_run).values(
                project_id=case.p,
                request_id=same_project,
                id="other-run",
                stage_id=REGISTRY.workflows["feature"].planning[0],
                scope="request",
                status="cancelled",
                revision=1,
            )
        )
        conn.execute(
            insert(t.attempt).values(
                project_id=case.p,
                request_id=same_project,
                stage_run_id="other-run",
                id="other-attempt",
                generation=1,
                policy_epoch=0,
            )
        )
        conn.execute(
            insert(t.recovery_step).values(
                project_id=case.p,
                attempt_id="other-attempt",
                step="process",
                result={"status": "unknown"},
                at=case.at,
            )
        )
        conn.execute(
            insert(t.attempt).values(
                project_id=other.p,
                request_id=other.r,
                stage_run_id=other.run,
                id=case.lease.attempt_id,
                generation=2,
                policy_epoch=0,
            )
        )
        conn.execute(
            insert(t.recovery_step).values(
                project_id=other.p,
                attempt_id=case.lease.attempt_id,
                step="process",
                result={"status": "unknown"},
                at=case.at,
            )
        )
        conn.execute(
            insert(t.stage_run).values(
                project_id=other.p,
                request_id=same_id_other_project,
                id="duplicate-run",
                stage_id=REGISTRY.workflows["feature"].planning[0],
                scope="request",
                status="cancelled",
                revision=1,
            )
        )
        conn.execute(
            insert(t.attempt).values(
                project_id=other.p,
                request_id=same_id_other_project,
                stage_run_id="duplicate-run",
                id="other-attempt",
                generation=1,
                policy_epoch=0,
            )
        )
        assert not conn.scalar(select(unresolved(case.p, case.r)))


def test_unresolved_open_runtime_is_scoped_to_request_and_project(engine, commit_case, make_request):
    from aegisflow.orchestration.release import unresolved

    case, other = commit_case(), commit_case()
    same_project = make_request(case.p)
    same_id_other_project = make_request(other.p, id=case.r)
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_profile).values(
                id="open-scope-profile",
                cli="x",
                cli_version="1",
                os="linux",
                backend="x",
                binary_sha256="a" * 64,
            )
        )
        for project, request, run, attempt in (
            (case.p, same_project, "other-run", "other-attempt"),
            (other.p, same_id_other_project, "duplicate-run", case.lease.attempt_id),
        ):
            conn.execute(
                insert(t.stage_run).values(
                    project_id=project,
                    request_id=request,
                    id=run,
                    stage_id=REGISTRY.workflows["feature"].planning[0],
                    scope="request",
                    status="cancelled",
                    revision=1,
                )
            )
            conn.execute(
                insert(t.attempt).values(
                    project_id=project,
                    request_id=request,
                    stage_run_id=run,
                    id=attempt,
                    generation=1,
                    policy_epoch=0,
                )
            )
            conn.execute(
                insert(t.runtime_attempt).values(
                    project_id=project,
                    attempt_id=attempt,
                    profile_id="open-scope-profile",
                    container_name=run,
                )
            )
        assert not conn.scalar(select(unresolved(case.p, case.r)))


@pytest.mark.parametrize("scope", ["project", "attempt"])
def test_unresolved_runtime_confirmation_matches_process(engine, commit_case, scope):
    from aegisflow.orchestration.release import unresolved

    case, other = commit_case(), commit_case()
    with engine.begin() as conn:
        conn.execute(
            insert(t.recovery_step).values(
                project_id=case.p,
                attempt_id=case.lease.attempt_id,
                step="process",
                result={"status": "unknown"},
                at=case.at,
            )
        )
        project, request, run = (
            (other.p, other.r, other.run) if scope == "project" else (case.p, case.r, case.run)
        )
        attempt_id = case.lease.attempt_id if scope == "project" else "different-attempt"
        conn.execute(
            insert(t.attempt).values(
                project_id=project,
                request_id=request,
                stage_run_id=run,
                id=attempt_id,
                generation=2,
                policy_epoch=0,
            )
        )
        conn.execute(
            insert(t.runtime_profile).values(
                id="scope-profile", cli="x", cli_version="1", os="linux", backend="x", binary_sha256="a" * 64
            )
        )
        conn.execute(
            insert(t.runtime_attempt).values(
                project_id=project,
                attempt_id=attempt_id,
                profile_id="scope-profile",
                container_name="scope",
                closed_at=case.at,
                extinction="confirmed",
            )
        )
        assert conn.scalar(select(unresolved(case.p, case.r)))


@pytest.mark.parametrize("kind", ["no_attempt", "unfinished", "no_error", "queued"])
def test_release_unstarted_run_does_not_consume_grant(engine, commit_case, kind):
    case = commit_case()
    with engine.begin() as conn:
        operation(conn, case, "unknown")
    assert recover(engine, case).action == "blocked"
    run_id = case.run
    with engine.begin() as conn:
        conn.execute(
            update(t.external_operation)
            .where(t.external_operation.c.project_id == case.p)
            .values(status="confirmed")
        )
        if kind == "no_attempt":
            original = next(row for row in rows(conn, t.stage_run, case) if row.id == case.run)
            values = dict(original._mapping)
            values.pop("seq")
            values.update(id="unstarted-run", run_no=2, status="cancelled")
            conn.execute(insert(t.stage_run).values(**values))
            run_id = "unstarted-run"
        elif kind == "unfinished":
            conn.execute(
                update(t.attempt)
                .where(t.attempt.c.id == case.lease.attempt_id)
                .values(ended_at=None, outcome=None)
            )
        elif kind == "no_error":
            conn.execute(
                update(t.attempt).where(t.attempt.c.id == case.lease.attempt_id).values(error_kind=None)
            )
        else:
            conn.execute(update(t.stage_run).where(t.stage_run.c.id == case.run).values(status="queued"))
        assert r._release(conn, case.p, case.r, prepared=(None, REGISTRY), policy=POLICY, now=case.at)
    with engine.connect() as conn:
        assert rows(conn, t.request, case)[0].status == "running"
        assert next(run for run in rows(conn, t.stage_run, case) if run.id == run_id).status == "queued"
        assert not rows(conn, t.retry_grant, case)
        decision = next(row for row in rows(conn, t.manager_decision, case) if row.rule == "reconciled")
        assert decision.action == "claim"


def test_waiting_bad_registry_falls_back(engine, commit_case, monkeypatch):
    case = commit_case()
    with engine.begin() as conn:
        operation(conn, case, "unknown")
    assert recover(engine, case).action == "blocked"
    with engine.begin() as conn:
        conn.execute(
            update(t.external_operation).where(t.external_operation.c.id == "op").values(status="confirmed")
        )

    def broken(*args, **kwargs):
        raise RuntimeError("bad snapshot")

    monkeypatch.setattr("aegisflow.orchestration.agent_runtime.prepare_registry", broken)
    assert r.release_waiting(engine, registry=REGISTRY, policy=POLICY, now=case.at) == 1
    with engine.connect() as conn:
        assert rows(conn, t.request, case)[0].blocked_reason == "crash"


@pytest.mark.parametrize(
    "error_kind", ["runtime", "value", "key", "assertion", "api", "artifact", "transition", "stale"]
)
def test_release_rolls_back_data_error(engine, commit_case, monkeypatch, error_kind):
    from aegisflow.api.errors import ApiError
    from aegisflow.contracts.artifacts import ArtifactError
    from aegisflow.orchestration.transitions import StaleRevision, TransitionRejected

    case = commit_case()
    with engine.begin() as conn:
        operation(conn, case, "unknown")
    assert recover(engine, case).action == "blocked"
    with engine.begin() as conn:
        conn.execute(
            update(t.external_operation).where(t.external_operation.c.id == "op").values(status="confirmed")
        )

    def broken(*args, **kwargs):
        errors = {
            "runtime": RuntimeError("invalid data"),
            "value": ValueError("invalid data"),
            "key": KeyError("invalid data"),
            "assertion": AssertionError("invalid data"),
            "api": ApiError(409, "invalid", "invalid data"),
            "artifact": ArtifactError("invalid"),
            "transition": TransitionRejected("invalid"),
            "stale": StaleRevision("invalid"),
        }
        raise errors[error_kind]

    monkeypatch.setattr("aegisflow.orchestration.release.finish_failure", broken)
    assert r.release_waiting(engine, registry=REGISTRY, policy=POLICY, now=case.at) == 1
    with engine.connect() as conn:
        row = rows(conn, t.request, case)[0]
        assert (row.status, row.blocked_reason) == ("blocked", "crash")
        assert not rows(conn, t.retry_grant, case)
        assert next(run for run in rows(conn, t.stage_run, case) if run.id == case.run).status == "cancelled"
        assert not [
            decision for decision in rows(conn, t.manager_decision, case) if decision.rule == "reconciled"
        ]
        assert not [event for event in rows(conn, t.event, case) if event.type == "request.reconciled"]


def test_task_recovery_matches_immediate_failure(engine, commit_case, task_run_seed):
    from aegisflow.orchestration.claim import Lease, claim

    immediate, delayed = commit_case("implement"), commit_case("implement")
    for case in (immediate, delayed):
        with engine.begin() as conn:
            task_run_seed.p, task_run_seed.r = case.p, case.r
            task_run_seed.approve(conn)
            digest = conn.scalar(select(t.plan.c.digest).where(t.plan.c.project_id == case.p))
            conn.execute(update(t.approval).where(t.approval.c.project_id == case.p).values(digest=digest))
            conn.execute(update(t.gate).where(t.gate.c.project_id == case.p).values(digest=digest))
    assert recover(engine, immediate).action == "requeued"
    with engine.begin() as conn:
        operation(conn, delayed, "unknown")
    assert recover(engine, delayed).action == "blocked"
    assert (
        r.reconcile_operations(
            engine, lambda _: ("confirmed", None), registry=REGISTRY, policy=POLICY, now=delayed.at
        )
        == 1
    )
    with engine.connect() as conn:

        def state(case):
            task = next(row for row in rows(conn, t.task, case) if row.id == case.task)
            run = next(row for row in rows(conn, t.stage_run, case) if row.id == case.run)
            request = rows(conn, t.request, case)[0]
            return task.status, run.status, request.status, request.blocked_reason

        assert state(delayed) == state(immediate)
    for case in (immediate, delayed):
        with engine.begin() as conn:
            lease = claim(conn, case.p, case.run, "new", policy=POLICY, now=case.at + timedelta(seconds=60))
        assert isinstance(lease, Lease)
        next_expired = r.ExpiredLease(
            **lease.model_dump(include={"project_id", "request_id", "run_id", "attempt_id", "generation"})
        )
        r.recover(
            engine, next_expired, lambda _: CLEAR, registry=REGISTRY, policy=POLICY, now=lease.expires_at
        )
    with engine.connect() as conn:
        assert state(delayed) == state(immediate)


def test_revoked_plan_refuses_claim_after_release(engine, commit_case, task_run_seed):
    from aegisflow.orchestration.claim import NotClaimed, claim

    case = commit_case("implement")
    with engine.begin() as conn:
        task_run_seed.p, task_run_seed.r = case.p, case.r
        task_run_seed.approve(conn)
        digest = conn.scalar(select(t.plan.c.digest).where(t.plan.c.project_id == case.p))
        conn.execute(update(t.approval).where(t.approval.c.project_id == case.p).values(digest=digest))
        conn.execute(update(t.gate).where(t.gate.c.project_id == case.p).values(digest=digest))
        operation(conn, case, "unknown")
    assert recover(engine, case).action == "blocked"
    assert (
        r.reconcile_operations(
            engine, lambda _: ("confirmed", None), registry=REGISTRY, policy=POLICY, now=case.at
        )
        == 1
    )
    with engine.begin() as conn:
        conn.execute(update(t.approval).where(t.approval.c.project_id == case.p).values(active=False))
        before = len(rows(conn, t.attempt, case))
        result = claim(conn, case.p, case.run, "new", policy=POLICY, now=case.at + timedelta(seconds=60))
        assert isinstance(result, NotClaimed) and result.reason == "gate"
        assert len(rows(conn, t.attempt, case)) == before


@pytest.mark.parametrize("caller", ["waiting", "operations"])
def test_bad_snapshot_does_not_stop_other_requests(engine, commit_case, monkeypatch, caller):
    from aegisflow.orchestration import agent_runtime

    cases = sorted((commit_case(), commit_case()), key=lambda case: case.p)
    for case in cases:
        with engine.begin() as conn:
            operation(conn, case, "unknown")
        assert recover(engine, case).action == "blocked"
    if caller == "waiting":
        with engine.begin() as conn:
            conn.execute(update(t.external_operation).values(status="confirmed"))
    original = agent_runtime.prepare_registry

    def prepare(engine, project_id, *args, **kwargs):
        if project_id == cases[0].p:
            raise RuntimeError("snapshot invalid")
        return original(engine, project_id, *args, **kwargs)

    monkeypatch.setattr(agent_runtime, "prepare_registry", prepare)
    if caller == "waiting":
        assert r.release_waiting(engine, registry=REGISTRY, policy=POLICY) == 2
    else:
        assert (
            r.reconcile_operations(engine, lambda _: ("confirmed", None), registry=REGISTRY, policy=POLICY)
            == 2
        )
    with engine.connect() as conn:
        assert rows(conn, t.request, cases[0])[0].blocked_reason == "crash"
        assert rows(conn, t.request, cases[1])[0].status == "running"


def test_bad_snapshot_does_not_stop_runtime_reconciliation(engine, commit_case, monkeypatch):
    from aegisflow.orchestration import agent_runtime
    from aegisflow.runtime import observe
    from aegisflow.runtime.docker import Docker
    from aegisflow.runtime.process import ExtinctionReceipt

    cases = (commit_case(), commit_case())
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_profile).values(
                id="broken-profile", cli="x", cli_version="1", os="linux", backend="x", binary_sha256="a" * 64
            )
        )
        for index, case in enumerate(cases):
            conn.execute(
                insert(t.runtime_attempt).values(
                    project_id=case.p,
                    attempt_id=case.lease.attempt_id,
                    profile_id="broken-profile",
                    container_name=f"broken-{index}",
                )
            )
    monkeypatch.setattr(
        observe, "terminate", lambda *_: ExtinctionReceipt(extinction="unknown", survivors=0, exit_code=None)
    )
    for case in cases:
        assert recover(engine, case, observe.runtime_probe(engine, Docker("test"))).action == "blocked"
    monkeypatch.setattr(
        observe,
        "terminate",
        lambda *_: ExtinctionReceipt(extinction="confirmed", survivors=0, exit_code=None),
    )
    original = agent_runtime.prepare_registry

    def prepare(engine, project_id, *args, **kwargs):
        if project_id == cases[0].p:
            raise RuntimeError("snapshot invalid")
        return original(engine, project_id, *args, **kwargs)

    monkeypatch.setattr(agent_runtime, "prepare_registry", prepare)
    assert observe.retry_unknown(engine, Docker("test"), registry=REGISTRY, policy=POLICY) == 2
    with engine.connect() as conn:
        assert rows(conn, t.request, cases[0])[0].blocked_reason == "crash"
        assert rows(conn, t.request, cases[1])[0].status == "running"


def test_waiting_continues_after_database_error(engine, commit_case, monkeypatch, caplog):
    from sqlalchemy.exc import SQLAlchemyError

    cases = sorted((commit_case(), commit_case()), key=lambda case: case.p)
    for case in cases:
        with engine.begin() as conn:
            operation(conn, case, "unknown")
        assert recover(engine, case).action == "blocked"
    with engine.begin() as conn:
        conn.execute(update(t.external_operation).values(status="confirmed"))
    original = r._release

    def release(conn, project_id, *args, **kwargs):
        if project_id == cases[0].p:
            raise SQLAlchemyError("private detail")
        return original(conn, project_id, *args, **kwargs)

    monkeypatch.setattr(r, "_release", release)
    assert r.release_waiting(engine, registry=REGISTRY, policy=POLICY) == 1
    assert "SQLAlchemyError" in caplog.text
    assert "private detail" not in caplog.text
    with engine.connect() as conn:
        assert rows(conn, t.request, cases[0])[0].blocked_reason == "reconciliation_required"
        assert rows(conn, t.request, cases[1])[0].status == "running"


def test_worker_idle_cycle_releases_confirmed_request(engine, commit_case, monkeypatch):
    from unittest.mock import MagicMock

    from aegisflow.orchestration.worker import WorkerService

    case = commit_case()
    with engine.begin() as conn:
        operation(conn, case, "unknown")
    assert recover(engine, case).action == "blocked"
    with engine.begin() as conn:
        conn.execute(
            update(t.external_operation).where(t.external_operation.c.id == "op").values(status="confirmed")
        )
    service = WorkerService(engine, MagicMock(), MagicMock(), REGISTRY, POLICY, "")
    for name in (
        "_beat",
        "_repositories",
        "_relay",
        "_redeliver",
        "_recover",
        "_sweep",
        "_fairness",
        "_probe",
        "_library",
        "_scan_library",
    ):
        monkeypatch.setattr(service, name, lambda: 0)
    monkeypatch.setattr("aegisflow.ask_manager.schedule.run_due", lambda *args: 0)
    service.tick()
    with engine.connect() as conn:
        assert rows(conn, t.request, case)[0].status == "running"
        assert len(rows(conn, t.retry_grant, case)) == 1


@pytest.mark.parametrize(
    "status,reason",
    [
        ("paused", None),
        ("paused", "reconciliation_required"),
        ("cancelled", None),
        ("merged", None),
        ("blocked", "quota"),
    ],
)
def test_release_preserves_other_stops(engine, commit_case, status, reason):
    from aegisflow.orchestration.release import release

    case = commit_case()
    with engine.begin() as conn:
        conn.execute(
            update(t.request).where(t.request.c.id == case.r).values(status=status, blocked_reason=reason)
        )
        row = rows(conn, t.request, case)[0]
        assert not release(conn, row, registry=REGISTRY, policy=POLICY, now=case.at)
        assert not r._release(conn, case.p, case.r, prepared=(None, REGISTRY), policy=POLICY, now=case.at)
    with engine.connect() as conn:
        row = rows(conn, t.request, case)[0]
        assert (row.status, row.blocked_reason) == (status, reason)
        assert not rows(conn, t.retry_grant, case)


def approve_recovery_plan(conn, case, task_run_seed, payload=None):
    from aegisflow.contracts.artifacts import Plan
    from aegisflow.contracts.base import digest_of

    if payload is not None:
        plan = Plan.model_validate(payload)
        plan = plan.model_copy(update={"digest": digest_of(plan, {"digest"})})
        conn.execute(
            update(t.plan)
            .where(t.plan.c.project_id == case.p)
            .values(payload=plan.model_dump(mode="json"), digest=plan.digest)
        )
    task_run_seed.p, task_run_seed.r = case.p, case.r
    task_run_seed.approve(conn)


def test_release_loads_failed_verify_report(engine, commit_case, task_run_seed):
    from aegisflow.contracts.base import canonical_json
    from aegisflow.contracts.entities import ErrorKind
    from aegisflow.orchestration.commit import fail_attempt

    case = commit_case("verify", final=True)
    value: dict[str, object] = dict(case.values["verify"], passed=False)
    (case.output / "verify.json").write_bytes(canonical_json(value))
    reports = outputs(case)
    with engine.begin() as conn:
        approve_recovery_plan(conn, case, task_run_seed)
        conn.execute(
            insert(t.runtime_profile).values(
                id="report-profile", cli="x", cli_version="1", os="linux", backend="x", binary_sha256="a" * 64
            )
        )
        conn.execute(
            insert(t.runtime_attempt).values(
                project_id=case.p,
                attempt_id=case.lease.attempt_id,
                profile_id="report-profile",
                container_name="report",
            )
        )
        assert (
            fail_attempt(
                conn,
                case.lease,
                ErrorKind.TEST_FAIL,
                registry=REGISTRY,
                policy=POLICY,
                reports=reports,
                now=case.at,
            ).reason
            == "reconciliation_required"
        )
        conn.execute(
            update(t.runtime_attempt)
            .where(t.runtime_attempt.c.attempt_id == case.lease.attempt_id)
            .values(closed_at=case.at, extinction="confirmed")
        )
        assert r._release(conn, case.p, case.r, prepared=(None, REGISTRY), policy=POLICY, now=case.at)
    with engine.connect() as conn:
        assert rows(conn, t.request, case)[0].status == "running"
        assert any(
            run.task_id == case.task
            and run.stage_id == REGISTRY.workflows["feature"].per_task[0]
            and run.status == "queued"
            for run in rows(conn, t.stage_run, case)
        )


def test_release_unreadable_verify_report_blocks_real_error(engine, commit_case):
    from aegisflow.contracts.base import canonical_json
    from aegisflow.contracts.entities import ErrorKind
    from aegisflow.orchestration.commit import fail_attempt

    case = commit_case("verify", final=True)
    (case.output / "verify.json").write_bytes(canonical_json(dict(case.values["verify"], passed=False)))
    reports = outputs(case)
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_profile).values(
                id="unreadable-profile",
                cli="x",
                cli_version="1",
                os="linux",
                backend="x",
                binary_sha256="a" * 64,
            )
        )
        conn.execute(
            insert(t.runtime_attempt).values(
                project_id=case.p,
                attempt_id=case.lease.attempt_id,
                profile_id="unreadable-profile",
                container_name="unreadable",
            )
        )
        assert (
            fail_attempt(
                conn,
                case.lease,
                ErrorKind.TEST_FAIL,
                registry=REGISTRY,
                policy=POLICY,
                reports=reports,
                now=case.at,
            ).reason
            == "reconciliation_required"
        )
        conn.execute(
            update(t.artifact).where(t.artifact.c.attempt_id == case.lease.attempt_id).values(content={})
        )
        conn.execute(
            update(t.runtime_attempt)
            .where(t.runtime_attempt.c.attempt_id == case.lease.attempt_id)
            .values(closed_at=case.at, extinction="confirmed")
        )
        assert r._release(conn, case.p, case.r, prepared=(None, REGISTRY), policy=POLICY, now=case.at)
    with engine.connect() as conn:
        row = rows(conn, t.request, case)[0]
        assert (row.status, row.blocked_reason) == ("blocked", "test_fail")
        decision = next(row for row in rows(conn, t.manager_decision, case) if row.rule == "reconciled")
        stage_id = next(run.stage_id for run in rows(conn, t.stage_run, case) if run.id == case.run)
        assert decision.before["stage"] == stage_id and decision.after == {"allowed": False}


@pytest.mark.parametrize("unreadable", [False, True])
def test_task_verify_release_targets_its_task_among_three(engine, commit_case, task_run_seed, unreadable):
    from aegisflow.contracts.base import canonical_json
    from aegisflow.contracts.entities import ErrorKind
    from aegisflow.orchestration.commit import fail_attempt
    from aegisflow.orchestration.registry import RequestFlags

    case = commit_case("verify")
    value: dict[str, object] = dict(case.values["verify"], passed=False)
    value["commands"] = [dict(cmd="test", exit_code=1, duration_s=1.0, output_tail="")]
    value["suites"] = [
        dict(
            id="unit",
            executed=1,
            passed=0,
            failed=1,
            skipped=0,
            test_ids=["tests/one.py::bad"],
            failed_ids=["tests/one.py::bad"],
        )
    ]
    (case.output / "verify.json").write_bytes(canonical_json(value))
    reports = outputs(case)
    with engine.begin() as conn:
        plan = rows(conn, t.plan, case)[0]
        payload = dict(plan.payload)
        original = payload["tasks"][0]
        payload["tasks"] = [
            dict(original, key=key, depends_on=[]) for key in ("TASK-000", "TASK-001", "TASK-002")
        ]
        approve_recovery_plan(conn, case, task_run_seed, payload)
        for key in ("TASK-000", "TASK-002"):
            conn.execute(
                insert(t.task).values(
                    project_id=case.p,
                    request_id=case.r,
                    id=key,
                    key=key,
                    title=key,
                    status="completed",
                    revision=1,
                    token_estimate=1,
                )
            )
        steps = REGISTRY.expand(
            "feature",
            RequestFlags(touches_ui=False, touches_backend=False, has_approved_baseline=False),
            {key: () for key in ("TASK-000", "TASK-001", "TASK-002")},
        )
        index = next(
            i for i, step in enumerate(steps) if step.stage_id == "verify" and step.task_key == "TASK-001"
        )
        conn.execute(update(t.request).where(t.request.c.id == case.r).values(cursor=index))
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == case.run).values(step_index=index))
        conn.execute(
            insert(t.runtime_profile).values(
                id="task-verify-profile",
                cli="x",
                cli_version="1",
                os="linux",
                backend="x",
                binary_sha256="a" * 64,
            )
        )
        conn.execute(
            insert(t.runtime_attempt).values(
                project_id=case.p,
                attempt_id=case.lease.attempt_id,
                profile_id="task-verify-profile",
                container_name="task-verify",
            )
        )
        assert (
            fail_attempt(
                conn,
                case.lease,
                ErrorKind.TEST_FAIL,
                registry=REGISTRY,
                policy=POLICY,
                reports=reports,
                now=case.at,
            ).reason
            == "reconciliation_required"
        )
        if unreadable:
            conn.execute(
                update(t.artifact).where(t.artifact.c.attempt_id == case.lease.attempt_id).values(content={})
            )
        conn.execute(
            update(t.runtime_attempt)
            .where(t.runtime_attempt.c.attempt_id == case.lease.attempt_id)
            .values(closed_at=case.at, extinction="confirmed")
        )
        assert r._release(conn, case.p, case.r, prepared=(None, REGISTRY), policy=POLICY, now=case.at)
    with engine.connect() as conn:
        request = rows(conn, t.request, case)[0]
        if unreadable:
            assert (request.status, request.blocked_reason) == ("blocked", "test_fail")
        else:
            queued = [run for run in rows(conn, t.stage_run, case) if run.status == "queued"]
            assert len(queued) == 1
            assert queued[0].task_id == case.task
            assert queued[0].stage_id == REGISTRY.workflows["feature"].per_task[0]


def test_request_verify_release_uses_report_to_choose_middle_task(engine, commit_case, task_run_seed):
    from aegisflow.contracts.base import canonical_json
    from aegisflow.contracts.entities import ErrorKind
    from aegisflow.orchestration.commit import fail_attempt
    from aegisflow.orchestration.registry import RequestFlags

    case = commit_case("verify", final=True)
    value: dict[str, object] = dict(case.values["verify"], passed=False)
    value["commands"] = [dict(cmd="test", exit_code=1, duration_s=1.0, output_tail="")]
    value["suites"] = [
        dict(
            id="unit",
            executed=1,
            passed=0,
            failed=1,
            skipped=0,
            test_ids=["tests/one.py::bad"],
            failed_ids=["tests/one.py::bad"],
        )
    ]
    (case.output / "verify.json").write_bytes(canonical_json(value))
    reports = outputs(case)
    with engine.begin() as conn:
        plan = rows(conn, t.plan, case)[0]
        payload = dict(plan.payload)
        original = payload["tasks"][0]
        specs = (("TASK-000", "tests/zero.py"), ("TASK-001", "tests/one.py"), ("TASK-002", "tests/two.py"))
        payload["tasks"] = [
            dict(original, key=key, allowed_files=[path], depends_on=[]) for key, path in specs
        ]
        approve_recovery_plan(conn, case, task_run_seed, payload)
        for key, _ in (specs[0], specs[2]):
            conn.execute(
                insert(t.task).values(
                    project_id=case.p,
                    request_id=case.r,
                    id=key,
                    key=key,
                    title=key,
                    status="completed",
                    revision=1,
                    token_estimate=1,
                )
            )
        steps = REGISTRY.expand(
            "feature",
            RequestFlags(touches_ui=False, touches_backend=False, has_approved_baseline=False),
            {key: () for key, _ in specs},
        )
        index = max(i for i, step in enumerate(steps) if step.stage_id == "verify")
        conn.execute(update(t.request).where(t.request.c.id == case.r).values(cursor=index))
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == case.run).values(step_index=index))
        conn.execute(
            insert(t.runtime_profile).values(
                id="request-verify-profile",
                cli="x",
                cli_version="1",
                os="linux",
                backend="x",
                binary_sha256="a" * 64,
            )
        )
        conn.execute(
            insert(t.runtime_attempt).values(
                project_id=case.p,
                attempt_id=case.lease.attempt_id,
                profile_id="request-verify-profile",
                container_name="request-verify",
            )
        )
        assert (
            fail_attempt(
                conn,
                case.lease,
                ErrorKind.TEST_FAIL,
                registry=REGISTRY,
                policy=POLICY,
                reports=reports,
                now=case.at,
            ).reason
            == "reconciliation_required"
        )
        conn.execute(
            update(t.runtime_attempt)
            .where(t.runtime_attempt.c.attempt_id == case.lease.attempt_id)
            .values(closed_at=case.at, extinction="confirmed")
        )
        assert r._release(conn, case.p, case.r, prepared=(None, REGISTRY), policy=POLICY, now=case.at)
    with engine.connect() as conn:
        queued = [run for run in rows(conn, t.stage_run, case) if run.status == "queued"]
        assert len(queued) == 1
        assert queued[0].task_id == case.task
        assert queued[0].stage_id == REGISTRY.workflows["feature"].per_task[0]


@pytest.mark.parametrize("scope", ["project", "attempt", "kind"])
def test_release_reads_only_reports_from_the_failed_attempt(engine, commit_case, scope):
    from aegisflow.contracts.base import canonical_json
    from aegisflow.contracts.entities import ErrorKind
    from aegisflow.orchestration.commit import fail_attempt
    from tests.api.conftest import artifact_row

    case, other = commit_case("verify", final=True), commit_case()
    (case.output / "verify.json").write_bytes(canonical_json(dict(case.values["verify"], passed=False)))
    reports = outputs(case)
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_profile).values(
                id="report-scope-profile",
                cli="x",
                cli_version="1",
                os="linux",
                backend="x",
                binary_sha256="a" * 64,
            )
        )
        conn.execute(
            insert(t.runtime_attempt).values(
                project_id=case.p,
                attempt_id=case.lease.attempt_id,
                profile_id="report-scope-profile",
                container_name="report-scope",
            )
        )
        assert (
            fail_attempt(
                conn,
                case.lease,
                ErrorKind.TEST_FAIL,
                registry=REGISTRY,
                policy=POLICY,
                reports=reports,
                now=case.at,
            ).reason
            == "reconciliation_required"
        )
        if scope == "project":
            project, request, run, attempt = other.p, other.r, other.run, case.lease.attempt_id
            conn.execute(
                insert(t.attempt).values(
                    project_id=project,
                    request_id=request,
                    stage_run_id=run,
                    id=attempt,
                    generation=2,
                    policy_epoch=0,
                )
            )
        elif scope == "attempt":
            project, request = case.p, case.r
            source = next(row for row in rows(conn, t.attempt, case) if row.id != case.lease.attempt_id)
            run, attempt = source.stage_run_id, source.id
        else:
            project, request, run, attempt = case.p, case.r, case.run, case.lease.attempt_id
        conn.execute(
            insert(t.artifact).values(
                **artifact_row(
                    project, request, run, attempt, "plan" if scope == "kind" else "verify", content={}
                )
            )
        )
        conn.execute(
            update(t.runtime_attempt)
            .where(
                t.runtime_attempt.c.project_id == case.p,
                t.runtime_attempt.c.attempt_id == case.lease.attempt_id,
            )
            .values(closed_at=case.at, extinction="confirmed")
        )
        assert r._release(conn, case.p, case.r, prepared=(None, REGISTRY), policy=POLICY, now=case.at)
        assert rows(conn, t.request, case)[0].status == "running"
        assert rows(conn, t.retry_grant, case)


@pytest.mark.parametrize("missing", ["registry", "previous_status", "run", "lease"])
def test_release_invalid_data_falls_back_to_crash(engine, commit_case, missing):
    case = commit_case()
    with engine.begin() as conn:
        operation(conn, case, "unknown")
    assert recover(engine, case).action == "blocked"
    with engine.begin() as conn:
        conn.execute(
            update(t.external_operation).where(t.external_operation.c.id == "op").values(status="confirmed")
        )
        if missing == "previous_status":
            conn.execute(update(t.request).where(t.request.c.id == case.r).values(previous_status=None))
        elif missing == "run":
            conn.execute(update(t.stage_run).where(t.stage_run.c.id == case.run).values(status="failed"))
        elif missing == "lease":
            conn.execute(
                update(t.attempt).where(t.attempt.c.id == case.lease.attempt_id).values(lease_expires_at=None)
            )
        assert r._release(
            conn,
            case.p,
            case.r,
            prepared=None if missing == "registry" else (None, REGISTRY),
            policy=POLICY,
            now=case.at,
        )
    with engine.connect() as conn:
        row = rows(conn, t.request, case)[0]
        assert (row.status, row.blocked_reason) == ("blocked", "crash")


@pytest.mark.parametrize("missing", ["run", "previous_status", "registry"])
def test_release_handles_missing_run_or_status_directly(engine, commit_case, missing):
    from aegisflow.orchestration.release import release

    case = commit_case()
    with engine.begin() as conn:
        operation(conn, case, "unknown")
    assert recover(engine, case).action == "blocked"
    with engine.begin() as conn:
        conn.execute(
            update(t.external_operation)
            .where(t.external_operation.c.project_id == case.p)
            .values(status="confirmed")
        )
        if missing == "run":
            conn.execute(update(t.stage_run).where(t.stage_run.c.id == case.run).values(status="failed"))
        elif missing == "previous_status":
            conn.execute(update(t.request).where(t.request.c.id == case.r).values(previous_status=None))
        row = rows(conn, t.request, case)[0]
        assert release(
            conn, row, registry=None if missing == "registry" else REGISTRY, policy=POLICY, now=case.at
        )
        assert rows(conn, t.request, case)[0].blocked_reason == "crash"


@pytest.mark.parametrize("missing", ["lease", "extra_attempts"])
def test_release_rejects_invalid_data_with_explicit_error(engine, commit_case, monkeypatch, missing):
    from aegisflow.orchestration.release import release

    case = commit_case()
    with engine.begin() as conn:
        operation(conn, case, "unknown")
    assert recover(engine, case).action == "blocked"
    with engine.begin() as conn:
        conn.execute(
            update(t.external_operation)
            .where(t.external_operation.c.project_id == case.p)
            .values(status="confirmed")
        )
        if missing == "lease":
            conn.execute(
                update(t.attempt).where(t.attempt.c.id == case.lease.attempt_id).values(lease_expires_at=None)
            )
        else:
            scalar = conn.scalar

            def missing_count(statement, *args, **kwargs):
                if "request.extra_attempts" in str(statement):
                    return None
                return scalar(statement, *args, **kwargs)

            monkeypatch.setattr(conn, "scalar", missing_count)
        row = rows(conn, t.request, case)[0]
        with pytest.raises(ValueError, match="^reconciliation_run_invalid$"):
            with conn.begin_nested():
                release(conn, row, registry=REGISTRY, policy=POLICY, now=case.at)
        assert rows(conn, t.request, case)[0].blocked_reason == "reconciliation_required"


@pytest.mark.parametrize("missing", ["pin", "policy", "previous_status", "run"])
def test_owner_can_retry_after_release_fallback(engine, commit_case, owner, product, missing):
    from aegisflow.api.commands import CommandContext, Recorded
    from aegisflow.api.controls import VersionBody, _retry_request
    from aegisflow.api.sessions import Actor, SessionStore
    from aegisflow.context import agent_versions
    from aegisflow.db.engine import etag_of

    case = commit_case()
    bundle = agent_versions.installed_bundle(*product) if missing == "pin" else None
    with engine.begin() as conn:
        if bundle:
            agent_versions.save(conn, bundle, "installed", bundle.version)
            conn.execute(
                update(t.request).where(t.request.c.id == case.r).values(agent_version=bundle.version)
            )
        operation(conn, case, "unknown")
    assert recover(engine, case).action == "blocked"
    with engine.begin() as conn:
        conn.execute(
            update(t.external_operation)
            .where(t.external_operation.c.project_id == case.p)
            .values(status="confirmed")
        )
        if missing == "previous_status":
            conn.execute(update(t.request).where(t.request.c.id == case.r).values(previous_status=None))
        elif missing == "run":
            conn.execute(update(t.stage_run).where(t.stage_run.c.id == case.run).values(status="failed"))

    def broken(_):
        raise ValueError("snapshot invalid")

    assert (
        r.release_waiting(
            engine,
            registry=REGISTRY,
            policy=None if missing == "policy" else POLICY,
            resolver=broken if bundle else None,
            now=case.at,
        )
        == 1
    )
    with engine.begin() as conn:
        current = rows(conn, t.request, case)[0]
        assert (current.status, current.blocked_reason) == ("blocked", "crash")
        sessions = SessionStore(engine)
        sessions.clock = lambda: case.at
        ctx = CommandContext(
            engine=engine,
            sessions=sessions,
            token="unused",
            actor=Actor(id=owner, kind="owner"),
            project_id=case.p,
            idempotency_key="owner-retry",
            trace_id="test",
            if_match=etag_of(current.id, current.revision),
        )
        # Bộ nạp đã phục hồi trước khi chủ thử lại pin cũ.
        registry = agent_versions.materialize(bundle).registry if bundle else REGISTRY
        result = _retry_request(
            ctx,
            registry,
            case.r,
            VersionBody(revision=current.revision),
            conn,
            agent_version=bundle.version if bundle else None,
        )
        assert isinstance(result, Recorded)
        current = rows(conn, t.request, case)[0]
        assert current.status == "planning" and current.blocked_reason is None
        assert any(
            row.topic == "request.advance" and row.payload["request_id"] == case.r
            for row in rows(conn, t.outbox, case)
        )
        assert any(row.cause == "owner" for row in rows(conn, t.retry_grant, case))
        from aegisflow.orchestration.relay import advance_request

        created = advance_request(conn, case.p, case.r, registry, case.at)
        assert created
        assert all(row.status == "queued" for row in rows(conn, t.stage_run, case) if row.id in created)


@pytest.mark.parametrize("enabled", [False, True])
def test_release_opens_manager_case_after_retry_limit(engine, commit_case, enabled):
    case = commit_case("implement")
    with engine.begin() as conn:
        conn.execute(
            update(t.safe_setting)
            .where(t.safe_setting.c.key == "manager_fix")
            .values(value={"enabled": enabled})
        )
        conn.execute(update(t.request).where(t.request.c.id == case.r).values(extra_attempts=4))
        operation(conn, case, "unknown")
    assert recover(engine, case).action == "blocked"
    assert (
        r.reconcile_operations(
            engine, lambda _: ("confirmed", None), registry=REGISTRY, policy=POLICY, now=case.at
        )
        == 1
    )
    with engine.connect() as conn:
        request = rows(conn, t.request, case)[0]
        cases = rows(conn, t.manager_case, case)
        if enabled:
            assert request.blocked_reason == "manager_fixing"
            assert len(cases) == 1 and cases[0].attempt_id == case.lease.attempt_id
        else:
            assert (request.status, request.blocked_reason) == ("failed", "retry_limit")
            assert not cases


def test_worker_confirms_unknown_runtime_and_releases(engine, commit_case, monkeypatch):
    from unittest.mock import MagicMock

    from aegisflow.orchestration.worker import WorkerService
    from aegisflow.runtime import observe
    from aegisflow.runtime.process import ExtinctionReceipt

    case = commit_case()
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_profile).values(
                id="worker-profile", cli="x", cli_version="1", os="linux", backend="x", binary_sha256="a" * 64
            )
        )
        conn.execute(
            insert(t.runtime_attempt).values(
                project_id=case.p,
                attempt_id=case.lease.attempt_id,
                profile_id="worker-profile",
                container_name="worker",
            )
        )
    monkeypatch.setattr(
        observe, "terminate", lambda *_: ExtinctionReceipt(extinction="unknown", survivors=0, exit_code=None)
    )
    assert recover(engine, case, observe.runtime_probe(engine, MagicMock())).action == "blocked"
    monkeypatch.setattr(
        observe,
        "terminate",
        lambda *_: ExtinctionReceipt(extinction="confirmed", survivors=0, exit_code=None),
    )
    service = WorkerService(engine, MagicMock(), MagicMock(), REGISTRY, POLICY, "", docker=MagicMock())
    for name in (
        "_beat",
        "_repositories",
        "_relay",
        "_redeliver",
        "_recover",
        "_sweep",
        "_fairness",
        "_probe",
        "_library",
        "_scan_library",
    ):
        monkeypatch.setattr(service, name, lambda: 0)
    monkeypatch.setattr("aegisflow.ask_manager.schedule.run_due", lambda *args: 0)
    service.tick()
    with engine.connect() as conn:
        assert rows(conn, t.request, case)[0].status == "running"
        assert rows(conn, t.runtime_attempt, case)[0].extinction == "confirmed"
        assert len(rows(conn, t.retry_grant, case)) == 1


def test_task_verify_release_matches_immediate_failure_rows(engine, commit_case, task_run_seed):
    from aegisflow.contracts.base import canonical_json
    from aegisflow.contracts.entities import ErrorKind
    from aegisflow.orchestration.commit import fail_attempt
    from aegisflow.orchestration.registry import RequestFlags

    states = []
    for delayed in (False, True):
        case = commit_case("verify")
        value: dict[str, object] = dict(case.values["verify"], passed=False)
        value["commands"] = [dict(cmd="test", exit_code=1, duration_s=1.0, output_tail="")]
        value["suites"] = [
            dict(
                id="unit",
                executed=1,
                passed=0,
                failed=1,
                skipped=0,
                test_ids=["tests/one.py::bad"],
                failed_ids=["tests/one.py::bad"],
            )
        ]
        (case.output / "verify.json").write_bytes(canonical_json(value))
        reports = outputs(case)
        with engine.begin() as conn:
            plan = rows(conn, t.plan, case)[0]
            payload = dict(plan.payload)
            original = payload["tasks"][0]
            keys = ("TASK-000", "TASK-001", "TASK-002")
            payload["tasks"] = [dict(original, key=key, depends_on=[]) for key in keys]
            approve_recovery_plan(conn, case, task_run_seed, payload)
            for key in (keys[0], keys[2]):
                conn.execute(
                    insert(t.task).values(
                        project_id=case.p,
                        request_id=case.r,
                        id=key,
                        key=key,
                        title=key,
                        status="completed",
                        revision=1,
                        token_estimate=1,
                    )
                )
            steps = REGISTRY.expand(
                "feature",
                RequestFlags(touches_ui=False, touches_backend=False, has_approved_baseline=False),
                {key: () for key in keys},
            )
            index = next(
                i for i, step in enumerate(steps) if step.stage_id == "verify" and step.task_key == "TASK-001"
            )
            conn.execute(update(t.request).where(t.request.c.id == case.r).values(cursor=index))
            conn.execute(update(t.stage_run).where(t.stage_run.c.id == case.run).values(step_index=index))
            if delayed:
                conn.execute(
                    insert(t.runtime_profile).values(
                        id="compare-profile",
                        cli="x",
                        cli_version="1",
                        os="linux",
                        backend="x",
                        binary_sha256="a" * 64,
                    )
                )
                conn.execute(
                    insert(t.runtime_attempt).values(
                        project_id=case.p,
                        attempt_id=case.lease.attempt_id,
                        profile_id="compare-profile",
                        container_name="compare",
                    )
                )
            result = fail_attempt(
                conn,
                case.lease,
                ErrorKind.TEST_FAIL,
                registry=REGISTRY,
                policy=POLICY,
                reports=reports,
                now=case.at,
            )
            if delayed:
                assert result.reason == "reconciliation_required"
                conn.execute(
                    update(t.runtime_attempt)
                    .where(t.runtime_attempt.c.project_id == case.p)
                    .values(closed_at=case.at, extinction="confirmed")
                )
                assert r._release(conn, case.p, case.r, prepared=(None, REGISTRY), policy=POLICY, now=case.at)
                assert rows(conn, t.request, case)[0].status == "running"
                decision = next(
                    row for row in rows(conn, t.manager_decision, case) if row.rule == "reconciled"
                )
                assert decision.action == "route"
                stage_id = next(run.stage_id for run in rows(conn, t.stage_run, case) if run.id == case.run)
                assert decision.before["stage"] == stage_id and decision.after == {"allowed": True}
                event_row = next(row for row in rows(conn, t.event, case) if row.type == "request.reconciled")
                assert event_row.payload["reason"] == "route"
            tasks = rows(conn, t.task, case)
            task_keys = {row.id: row.key for row in tasks}
            request = rows(conn, t.request, case)[0]
            runs = rows(conn, t.stage_run, case)
            states.append(
                (
                    (request.status, request.blocked_reason, request.cursor, request.extra_attempts),
                    sorted(
                        (row.key, row.status, row.retry_temporary, row.retry_fix, row.retry_scope)
                        for row in tasks
                    ),
                    sorted(
                        (row.stage_id, row.step_index, task_keys.get(row.task_id), row.status, row.run_no)
                        for row in runs
                    ),
                    sorted(
                        (
                            (row.error_kind, row.outcome, row.holds_write)
                            for row in rows(conn, t.attempt, case)
                        ),
                        key=repr,
                    ),
                    sorted(
                        (task_keys.get(row.task_id), row.cause, row.ordinal)
                        for row in rows(conn, t.retry_grant, case)
                    ),
                    sorted(
                        (
                            row.kind,
                            row.scope,
                            task_keys.get(row.task_id),
                            row.content.get("passed") if isinstance(row.content, dict) else None,
                        )
                        for row in rows(conn, t.artifact, case)
                    ),
                    sorted(
                        (row.topic, row.done_at is not None, row.error_code)
                        for row in rows(conn, t.outbox, case)
                    ),
                )
            )
            queued = [run for run in runs if run.status == "queued"]
            assert len(queued) == 1 and queued[0].task_id == case.task
    assert states[0] == states[1]


def test_confirmed_runtime_overrides_old_process_observation(engine, commit_case):
    from aegisflow.orchestration.release import unresolved

    case = commit_case()
    with engine.begin() as conn:
        conn.execute(
            insert(t.recovery_step).values(
                project_id=case.p,
                attempt_id=case.lease.attempt_id,
                step="process",
                result={"status": "unknown"},
                at=case.at,
            )
        )
        conn.execute(
            insert(t.runtime_profile).values(
                id="confirmed-profile",
                cli="x",
                cli_version="1",
                os="linux",
                backend="x",
                binary_sha256="a" * 64,
            )
        )
        conn.execute(
            insert(t.runtime_attempt).values(
                project_id=case.p,
                attempt_id=case.lease.attempt_id,
                profile_id="confirmed-profile",
                container_name="confirmed",
                closed_at=case.at,
                extinction="confirmed",
            )
        )
        assert not conn.scalar(select(unresolved(case.p, case.r)))


def test_release_refuses_unresolved_work_directly(engine, commit_case):
    from aegisflow.orchestration.release import release

    case = commit_case()
    with engine.begin() as conn:
        operation(conn, case, "unknown")
    assert recover(engine, case).action == "blocked"
    with engine.begin() as conn:
        request = rows(conn, t.request, case)[0]
        assert not release(conn, request, registry=REGISTRY, policy=POLICY, now=case.at)
        assert rows(conn, t.request, case)[0].blocked_reason == "reconciliation_required"
        assert not rows(conn, t.retry_grant, case)


def test_release_locks_and_reloads_with_project_scope(engine, commit_case, monkeypatch):
    from types import SimpleNamespace

    from aegisflow.orchestration.release import release

    case = commit_case()
    with engine.begin() as conn:
        operation(conn, case, "unknown")
    assert recover(engine, case).action == "blocked"
    statements = []

    def capture(_conn, _cursor, statement, _parameters, _context, _many):
        statements.append(" ".join(statement.lower().split()))

    monkeypatch.setattr(
        "aegisflow.orchestration.release.finish_failure",
        lambda *args, **kwargs: SimpleNamespace(reason="crash", action="blocked"),
    )
    with engine.begin() as conn:
        conn.execute(
            update(t.external_operation)
            .where(t.external_operation.c.project_id == case.p)
            .values(status="confirmed")
        )
        request = rows(conn, t.request, case)[0]
        event.listen(engine, "before_cursor_execute", capture)
        try:
            assert release(conn, request, registry=REGISTRY, policy=POLICY, now=case.at)
        finally:
            event.remove(engine, "before_cursor_execute", capture)
    for table in ("task", "stage_run", "attempt"):
        lock = next(
            sql for sql in statements if sql.startswith(f"select {table}.id ") and "for update" in sql
        )
        assert f"{table}.project_id =" in lock and f"{table}.request_id =" in lock
    request_reads = [sql for sql in statements if " from request where " in sql and sql.startswith("select ")]
    assert len(request_reads) == 2
    assert all("request.project_id =" in sql and "request.id =" in sql for sql in request_reads)
    run_reads = [
        sql
        for sql in statements
        if " from stage_run where " in sql and sql.startswith("select ") and "for update" not in sql
    ]
    assert len(run_reads) == 2
    assert all("stage_run.project_id =" in sql for sql in run_reads)
    assert any("stage_run.id =" in sql for sql in run_reads)


def test_release_prefers_stored_error(engine, commit_case, monkeypatch):
    from aegisflow.contracts.entities import ErrorKind

    case = commit_case()
    with engine.begin() as conn:
        operation(conn, case, "unknown")
    assert recover(engine, case).action == "blocked"
    with engine.begin() as conn:
        conn.execute(
            update(t.external_operation)
            .where(t.external_operation.c.project_id == case.p)
            .values(status="confirmed")
        )
        monkeypatch.setattr("aegisflow.orchestration.release.stored_error", lambda *_: ErrorKind.AUTH)
        assert r._release(conn, case.p, case.r, prepared=(None, REGISTRY), policy=POLICY, now=case.at)
        request = rows(conn, t.request, case)[0]
        assert (request.status, request.blocked_reason) == ("blocked", "auth")
        assert not rows(conn, t.retry_grant, case)
        decision = next(row for row in rows(conn, t.manager_decision, case) if row.rule == "reconciled")
        assert decision.action == "auth"
        event_row = next(row for row in rows(conn, t.event, case) if row.type == "request.reconciled")
        assert event_row.payload["reason"] == "auth"
