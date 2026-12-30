"""Kiểm ngân sách trên worker thật và adapter giả."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, update

from aegisflow.api.blobs import BlobStore
from aegisflow.contracts.entities import ErrorKind
from aegisflow.db import tables as t
from aegisflow.execution.fake_adapter import FakeAdapter
from aegisflow.orchestration.claim import Lease, NotClaimed, claim
from aegisflow.orchestration.execute import run_stage
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.orchestration.relay import relay
from aegisflow.orchestration.worker import run_until_idle
from aegisflow.usage.policy import BudgetPolicy
from tests.orchestration.conftest import *  # noqa: F403
from tests.orchestration.conftest import REGISTRY
from tests.orchestration.test_simulation import simulate_to_pr
from tests.usage import assert_invariant

POLICY = EnginePolicy(backoff_s=1)


def token_limit(stage_id):
    budget = REGISTRY.stages[stage_id].budget
    assert budget is not None and budget.max_tokens is not None
    return budget.max_tokens


@pytest.fixture
def model_case(engine, make_project, make_request, tmp_path):
    def make(project=None):
        p = project or make_project("budget")
        r = make_request(p, workflow="small-change", base_sha="a" * 40)
        store = BlobStore(tmp_path / r)
        from aegisflow.orchestration.schedule import schedule_next

        with engine.begin() as conn:
            request = conn.execute(select(t.request).where(t.request.c.id == r).with_for_update()).one()
            (first,) = schedule_next(conn, request, registry=REGISTRY, now=datetime.now(UTC))
        assert (
            run_stage(engine, store, FakeAdapter(REGISTRY), REGISTRY, POLICY, p, first, "worker")
            == "accepted"
        )
        relay(engine, REGISTRY)
        with engine.connect() as conn:
            run = conn.execute(
                select(t.stage_run).where(t.stage_run.c.request_id == r, t.stage_run.c.status == "queued")
            ).one()
        assert REGISTRY.stages[run.stage_id].kind == "llm"
        return p, r, run, store

    return make


def execute(engine, case, adapter=None, registry=REGISTRY, **kwargs):
    p, _, run, store = case
    return run_stage(
        engine, store, adapter or FakeAdapter(registry), registry, POLICY, p, run.id, "worker", **kwargs
    )


def reservation(engine, run):
    with engine.connect() as conn:
        return conn.execute(
            select(t.reservation)
            .join(t.attempt, t.attempt.c.id == t.reservation.c.attempt_id)
            .where(t.attempt.c.stage_run_id == run.id)
        ).one()


def test_whole_request_receipts_and_funds(
    client, signed_in, member_project, bind_repository, engine, tmp_path
):
    seen = []
    fake = FakeAdapter(REGISTRY)

    class Audited:
        def run(self, data, output, stop):
            result = fake.run(data, output, stop)
            assert len(result.receipts) == (1 if REGISTRY.stages[data.stage_id].kind == "llm" else 0)
            seen.extend(result.receipts)
            return result

    simulate_to_pr(
        client, signed_in, member_project, bind_repository, engine, tmp_path, "small-change", False, Audited()
    )
    assert seen
    with engine.connect() as conn:
        receipts = conn.execute(select(t.usage_record)).all()
        assert receipts
        total = sum(u.payload["input_total"] + u.payload["output_total"] for u in receipts)
        funds = conn.execute(select(t.budget_fund)).all()
        assert all(f.held_tokens == 0 for f in funds)
        assert all(
            f.spent_tokens == total for f in funds if f.scope in ("global_day", "project_day", "request")
        )
        assert_invariant(conn)


@pytest.mark.parametrize(
    ("mode", "status"),
    [
        (None, "settled"),
        ("no receipt", "pending"),
        ("partial receipt", "pending"),
        ("over budget", "settled"),
    ],
)
def test_receipt_modes(engine, model_case, mode, status):
    case = model_case()
    p, r, run, _ = case
    adapter = FakeAdapter(REGISTRY, script={(run.stage_id, None, 1): mode} if mode else None)
    assert execute(engine, case, adapter) == "accepted"
    held = reservation(engine, run)
    assert held.status == status
    assert held.reserved_tokens == token_limit(run.stage_id)
    with engine.connect() as conn:
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.id == held.attempt_id)).one()
        assert attempt.reserved_tokens is None and attempt.pending_tokens is None
        records = conn.execute(select(t.usage_record)).all()
        assert len(records) == (0 if mode == "no receipt" else 1)
        if records:
            u = records[0].payload
            assert (
                u["project_id"],
                u["request_id"],
                u["stage_run_id"],
                u["attempt_id"],
                u["generation"],
            ) == (p, r, run.id, held.attempt_id, 1)
            assert u["cli"] and u["model"] and u["observed_at"]
            assert u["provider"] == "simulated" and u["adapter_call_key"] == held.attempt_id
        if mode == "over budget":
            assert held.spent_tokens > held.reserved_tokens


@pytest.mark.parametrize("fund", ["global_day", "project_day"])
def test_refused_claim_records_which_fund_is_short(engine, model_case, fund):
    p, r, run, _ = model_case()
    policy = BudgetPolicy.model_validate({f"{fund}_tokens": 1})
    with engine.begin() as conn:
        assert claim(conn, p, run.id, "worker", policy=POLICY, budget=policy) == NotClaimed(reason="budget")
    with engine.connect() as conn:
        payload = conn.scalar(
            select(t.event.c.payload).where(t.event.c.project_id == p, t.event.c.type == "request.blocked")
        )
        assert (payload["requestId"], payload["reason"], payload["fund"]) == (r, "budget", fund)


def test_refused_claim_blocks_without_attempt_or_retry(engine, model_case):
    p, r, run, _ = model_case()
    with engine.begin() as conn:
        result = claim(conn, p, run.id, "worker", policy=POLICY, budget=BudgetPolicy(global_day_tokens=1))
        assert result == NotClaimed(reason="budget")
    with engine.connect() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == r)).one()
        assert (row.status, row.blocked_reason) == ("blocked", "budget")
        assert (
            conn.scalar(select(func.count()).select_from(t.attempt).where(t.attempt.c.stage_run_id == run.id))
            == 0
        )
        assert conn.scalar(select(func.count()).select_from(t.retry_grant)) == 0
        assert conn.scalar(select(t.stage_run.c.status).where(t.stage_run.c.id == run.id)) == "cancelled"


@pytest.mark.parametrize("override", [True, False])
def test_active_time_excludes_approval_and_blocks_at_limit(engine, model_case, override):
    from aegisflow.usage.active import active_seconds

    p, r, run, _ = model_case()
    now = datetime.now(UTC)
    budget = REGISTRY.workflows["small-change"].budget
    assert budget is not None
    minutes = 1 if override else budget.max_minutes
    with engine.begin() as conn:
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.request_id == r)
            .values(
                started_at=now - timedelta(hours=2),
                ended_at=now - timedelta(hours=2) + timedelta(minutes=minutes),
            )
        )
        assert active_seconds(conn, p, r, now) == 60 * minutes
        assert active_seconds(conn, "other", r, now) == 0
        conn.execute(
            update(t.request).where(t.request.c.id == r).values(budget_minutes=1 if override else None)
        )
    with engine.begin() as conn:
        assert claim(conn, p, run.id, "worker", policy=POLICY, now=now) == NotClaimed(reason="budget_time")
        assert conn.scalar(select(t.request.c.blocked_reason).where(t.request.c.id == r)) == "budget_time"


def test_stage_timeout_stops_and_marks_unknown(engine, model_case):
    from time import sleep

    from aegisflow.execution.adapter import AdapterStopped

    case = model_case()
    stage = REGISTRY.stages[case[2].stage_id]
    assert stage.budget is not None
    short = stage.model_copy(update={"budget": stage.budget.model_copy(update={"max_minutes": 0.0001})})
    registry = REGISTRY.model_copy(update={"stages": dict(REGISTRY.stages) | {case[2].stage_id: short}})

    class Slow:
        def run(self, stage_input, output_dir, stop):
            for _ in range(100):
                if stop():
                    raise AdapterStopped()
                sleep(0.001)
            raise AssertionError("timeout did not stop adapter")

    assert execute(engine, case, Slow(), registry) == "failed"
    held = reservation(engine, case[2])
    assert held.status == "pending"
    with engine.connect() as conn:
        assert (
            conn.scalar(select(t.attempt.c.error_kind).where(t.attempt.c.id == held.attempt_id))
            == ErrorKind.TIMEOUT
        )


def test_recovery_crash_replay_and_new_room(engine, model_case):
    from aegisflow.orchestration.recovery import ExpiredLease, Observations, recover

    p, r, run, _ = model_case()
    with engine.begin() as conn:
        lease = claim(conn, p, run.id, "worker", policy=POLICY)
    assert isinstance(lease, Lease)
    expired = ExpiredLease(
        **lease.model_dump(include={"project_id", "request_id", "run_id", "attempt_id", "generation"})
    )

    def crash(_):
        assert reservation(engine, run).status == "pending"
        raise RuntimeError("probe interrupted")

    with pytest.raises(RuntimeError, match="probe interrupted"):
        recover(engine, expired, crash, registry=REGISTRY, policy=POLICY, now=lease.expires_at)

    def clear(_):
        return Observations(process="stopped", external="clear")

    assert (
        recover(engine, expired, clear, registry=REGISTRY, policy=POLICY, now=lease.expires_at).action
        == "requeued"
    )
    assert (
        recover(engine, expired, clear, registry=REGISTRY, policy=POLICY, now=lease.expires_at).action
        == "nothing"
    )
    with engine.begin() as conn:
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == run.id).values(not_before=None))
    with engine.begin() as conn:
        second = claim(
            conn, p, run.id, "new-worker", policy=POLICY, now=lease.expires_at + timedelta(seconds=2)
        )
        assert isinstance(second, Lease) and second.attempt_id != lease.attempt_id
        funds = conn.execute(select(t.budget_fund).where(t.budget_fund.c.scope == "request")).one()
        assert funds.held_tokens == 2 * token_limit(run.stage_id)
        assert (
            conn.scalar(select(func.count()).select_from(t.event).where(t.event.c.type == "budget.unknown"))
            == 1
        )


def test_cancel_crash_maintenance_marks_unknown(engine, model_case, record_property):
    from aegisflow.api.controls import _cancel_remaining
    from aegisflow.orchestration.worker import WorkerService

    p, r, run, store = model_case()
    with engine.begin() as conn:
        lease = claim(conn, p, run.id, "worker", policy=POLICY)
        request = conn.execute(select(t.request).where(t.request.c.id == r)).one()
        _cancel_remaining(conn, request, datetime.now(UTC) - timedelta(seconds=POLICY.worker_lost_s + 1))
        conn.execute(update(t.request).where(t.request.c.id == r).values(status="cancelled"))
    assert isinstance(lease, Lease)
    service = WorkerService(engine, store, FakeAdapter(REGISTRY), REGISTRY, POLICY, str(engine.url))
    from sqlalchemy import text

    with engine.connect() as conn:
        plan = conn.execute(
            text(
                "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) "
                "SELECT reservation.project_id, reservation.attempt_id FROM reservation "
                "JOIN attempt ON attempt.project_id=reservation.project_id "
                "AND attempt.id=reservation.attempt_id "
                "WHERE reservation.status='held' AND attempt.ended_at < :cutoff"
            ),
            {"cutoff": datetime.now(UTC) - timedelta(seconds=POLICY.worker_lost_s)},
        ).scalar_one()
        record_property("expired_reservations_explain_analyze", plan)
    service._sweep()
    service._sweep()
    held = reservation(engine, run)
    assert held.status == "pending" and held.spent_tokens == 0
    with engine.connect() as conn:
        assert (
            conn.scalar(select(func.count()).select_from(t.event).where(t.event.c.type == "budget.unknown"))
            == 1
        )


@pytest.mark.parametrize("failure", ["changed", "exhausted", "conflict"])
def test_settlement_precedes_completion_and_survives_conflict(engine, model_case, monkeypatch, failure):
    from aegisflow.contracts.usage import UsageConflict
    from aegisflow.orchestration import execute as module
    from aegisflow.usage.funds import FundsChanged

    fail = UsageConflict if failure == "conflict" else FundsChanged
    case = model_case()
    calls = []
    original = module.settle

    def settle(*args, **kwargs):
        calls.append(kwargs["final"])
        if fail is UsageConflict or failure == "exhausted" or len(calls) < 3:
            raise fail("conflict")
        return original(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(module, "settle", settle)
        original_accept = module.accept

        def accept(*args, **kwargs):
            assert reservation(engine, case[2]).status == ("settled" if failure == "changed" else "pending")
            return original_accept(*args, **kwargs)

        patch.setattr(module, "accept", accept)
        assert execute(engine, case) == "accepted"
    assert calls == [True] * (1 if fail is UsageConflict else 3)


@pytest.mark.parametrize("path", ["error", "raise", "stop", "external", "invalid", "spoof"])
def test_all_adapter_paths_account_before_output(engine, model_case, path, monkeypatch):
    from aegisflow.orchestration import execute as module

    case = model_case()
    p, r, run, _ = case
    fake = FakeAdapter(REGISTRY)
    original = module.fail_attempt

    def fail(*args, **kwargs):
        assert reservation(engine, run).status == (
            "pending" if path in ("raise", "stop", "external") else "settled"
        )
        return original(*args, **kwargs)

    monkeypatch.setattr(module, "fail_attempt", fail)

    class Adapter:
        def run(self, stage_input, output_dir, stop):
            assert reservation(engine, run).status == "held"
            if path == "raise":
                raise RuntimeError("adapter crashed")
            if path == "stop":
                from aegisflow.execution.adapter import AdapterStopped

                raise AdapterStopped()
            result = fake.run(stage_input, output_dir, stop)
            if path == "error":
                return result.model_copy(update={"error_kind": ErrorKind.CRASH})
            if path == "invalid":
                for file in output_dir.iterdir():
                    file.unlink()
            if path == "spoof":
                receipt = result.receipts[0].model_copy(
                    update=dict(
                        project_id="other",
                        request_id="other",
                        task_id="other",
                        stage_run_id="other",
                        attempt_id="other",
                        generation=99,
                    )
                )
                return result.model_copy(update={"receipts": (receipt,)})
            return result

    outcome = execute(engine, case, Adapter(), stop=(lambda: True) if path == "external" else None)
    assert outcome == ("accepted" if path == "spoof" else "stopped" if path == "external" else "failed")
    if path == "spoof":
        with engine.connect() as conn:
            u = conn.execute(select(t.usage_record)).one().payload
            assert (u["project_id"], u["request_id"], u["task_id"], u["stage_run_id"], u["generation"]) == (
                p,
                r,
                None,
                run.id,
                1,
            )
            assert u["attempt_id"] == reservation(engine, run).attempt_id


@pytest.mark.parametrize("kind", ["budget", "budget_time"])
def test_budget_retry_after_owner_raise(
    client, signed_in, member_project, bind_repository, engine, tmp_path, kind
):
    from uuid import uuid4

    from aegisflow.db.engine import etag_of
    from tests.api.test_fake_planning import create_and_drain
    from tests.orchestration.conftest import run_jobs
    from tests.orchestration.test_simulation_faults import approve

    p = member_project("budget-retry")
    bind_repository(p)
    store = BlobStore(tmp_path)
    request = create_and_drain(client, signed_in, engine, store, p)
    approve(client, signed_in, engine, p)
    with engine.begin() as conn:
        if kind == "budget":
            conn.execute(
                update(t.budget_fund)
                .where(t.budget_fund.c.scope == "request", t.budget_fund.c.scope_key == request.id)
                .values(limit_tokens=1)
            )
        else:
            now = datetime.now(UTC)
            conn.execute(update(t.request).where(t.request.c.id == request.id).values(budget_minutes=1))
            conn.execute(
                update(t.attempt)
                .where(t.attempt.c.request_id == request.id)
                .values(started_at=now - timedelta(minutes=2), ended_at=now - timedelta(minutes=1))
            )
    run_jobs(engine, store)
    for raised in (False, True):
        with engine.begin() as conn:
            row = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
            assert row.blocked_reason == kind
            attempts = conn.scalar(select(func.count()).select_from(t.attempt))
            if raised:
                conn.execute(
                    update(t.budget_fund)
                    .where(t.budget_fund.c.scope == "request")
                    .values(limit_tokens=800_000)
                )
                conn.execute(update(t.request).where(t.request.c.id == request.id).values(budget_minutes=90))
        response = client.post(
            f"/api/v1/projects/{p}/requests/{request.id}/retry",
            json={"revision": row.revision},
            headers=signed_in
            | {"Idempotency-Key": uuid4().hex, "If-Match": etag_of(request.id, row.revision)},
        )
        assert response.status_code == 200
        run_jobs(engine, store)
        with engine.connect() as conn:
            current = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
            assert current.status == ("pr_open" if raised else "blocked")
            if not raised:
                assert conn.scalar(select(func.count()).select_from(t.attempt)) == attempts
                assert conn.scalar(select(func.count()).select_from(t.retry_grant)) == 0


def test_receipt_after_cancel_charged_once_output_refused(engine, model_case):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from aegisflow.api.controls import _cancel_remaining
    from aegisflow.usage.reserve import settle

    case = model_case()
    p, r, run, _ = case
    barrier = Barrier(2, timeout=5)
    returned = []

    class Adapter:
        def run(self, stage_input, output_dir, stop):
            result = FakeAdapter(REGISTRY).run(stage_input, output_dir, lambda: False)
            returned.append(result)
            barrier.wait()
            barrier.wait()
            return result

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(execute, engine, case, Adapter())
        barrier.wait()
        with engine.begin() as conn:
            row = conn.execute(select(t.request).where(t.request.c.id == r).with_for_update()).one()
            _cancel_remaining(conn, row, datetime.now(UTC))
            conn.execute(
                update(t.request)
                .where(t.request.c.id == r)
                .values(status="cancelled", policy_epoch=row.policy_epoch + 1)
            )
        barrier.wait()
        assert future.result(timeout=10) == "rejected"
    held = reservation(engine, run)
    assert held.status == "settled" and held.spent_tokens == 116
    with engine.begin() as conn:
        record = conn.execute(select(t.usage_record)).one().payload
        from aegisflow.contracts.usage import UsageRecord

        settle(conn, p, held.id, (UsageRecord.model_validate(record),), final=True)
        assert conn.scalar(select(func.count()).select_from(t.usage_record)) == 1
        assert (
            conn.scalar(
                select(func.count()).select_from(t.artifact).where(t.artifact.c.attempt_id == held.attempt_id)
            )
            == 0
        )
        assert all(f.held_tokens == 0 for f in conn.execute(select(t.budget_fund)))


@pytest.mark.parametrize("cause", ["crash", "retry", "repair"])
def test_each_retry_and_repair_reserves_new(
    engine, client, signed_in, member_project, bind_repository, tmp_path, cause
):
    adapter = FakeAdapter(REGISTRY)
    writing = next(
        s
        for s in REGISTRY.workflows["small-change"].per_task
        if any(o.name == "diff" for o in REGISTRY.stages[s].outputs)
    )
    receipts = []

    class Adapter:
        def run(self, data, output, stop):
            if data.stage_id == writing:
                with engine.connect() as conn:
                    held = conn.execute(
                        select(t.reservation).where(t.reservation.c.attempt_id == data.attempt_id)
                    ).one()
                    assert held.status == "held"
                    receipts.append(held.id)
                if cause == "crash":
                    with engine.begin() as conn:
                        conn.execute(
                            update(t.budget_fund)
                            .where(
                                t.budget_fund.c.scope == "request",
                                t.budget_fund.c.scope_key == data.request_id,
                            )
                            .values(limit_tokens=2_000_000)
                        )
            result = adapter.run(data, output, stop)
            if data.stage_id == writing and len(receipts) == 1 and cause == "crash":
                raise RuntimeError("adapter crashed after model")
            if data.stage_id == writing and len(receipts) == 1 and cause == "retry":
                return result.model_copy(update={"error_kind": ErrorKind.CRASH})
            return result

    if cause == "repair":
        review = next(
            s
            for s in REGISTRY.workflows["small-change"].final.stages
            if any(o.name == "review" for o in REGISTRY.stages[s].outputs)
        )
        adapter.script[(review, None, 1)] = "report"
    # Backoff được tiến bằng dữ liệu test, không ngủ hay chạy model thật.
    from unittest.mock import patch

    from aegisflow.orchestration import execute as module

    original_fail = module.fail_attempt

    def fail(conn, *args, **kwargs):
        outcome = original_fail(conn, *args, **kwargs)
        conn.execute(update(t.stage_run).where(t.stage_run.c.not_before.is_not(None)).values(not_before=None))
        return outcome

    with patch.object(module, "fail_attempt", fail):
        simulate_to_pr(
            client,
            signed_in,
            member_project,
            bind_repository,
            engine,
            tmp_path,
            "small-change",
            False,
            Adapter(),
        )
    assert len(receipts) == 2 and len(set(receipts)) == 2
    with engine.connect() as conn:
        rows = conn.execute(select(t.reservation).where(t.reservation.c.id.in_(receipts))).all()
        assert [r.status for r in sorted(rows, key=lambda r: r.created_at)] == (
            ["pending", "settled"] if cause == "crash" else ["settled", "settled"]
        )
        assert_invariant(conn)


def test_console_reservations_override_seed_without_n_plus_one(engine, model_case, record_property):
    from pathlib import Path

    from sqlalchemy import event, insert

    from aegisflow.api.console_rows import load_request_views
    from aegisflow.settings import Settings
    from aegisflow.usage.reserve import mark_unknown

    p, r, run, store = model_case()
    with engine.begin() as conn:
        lease = claim(conn, p, run.id, "worker", policy=POLICY)
        assert isinstance(lease, Lease)
        conn.execute(
            insert(t.task).values(
                project_id=p,
                request_id=r,
                id="task",
                key="TASK-001",
                title="Task",
                status="running",
                revision=1,
                token_estimate=1,
            )
        )
        conn.execute(
            update(t.stage_run).where(t.stage_run.c.id == run.id).values(task_id="task", scope="task")
        )
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.id == lease.attempt_id)
            .values(reserved_tokens=7, pending_tokens=9)
        )

    def view():
        statements = []
        with engine.connect() as conn:
            rows = conn.execute(select(t.request).where(t.request.c.id == r)).all()

            def count(*args):
                statements.append(1)

            event.listen(conn, "after_cursor_execute", count)
            result = load_request_views(
                conn, REGISTRY, store, p, rows, Settings(database_url="test", data_dir=Path("/tmp"))
            )
            return result, len(statements)

    with engine.connect() as conn:
        from sqlalchemy import text

        plan = conn.execute(
            text(
                "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) SELECT * FROM reservation "
                "WHERE project_id=:project AND attempt_id IN (:attempt)"
            ),
            {"project": p, "attempt": lease.attempt_id},
        ).scalar_one()
        record_property("reservation_list_explain_analyze", plan)
    first, count = view()
    a = next(a for a in first["attempts"] if a.data.attempt_id == lease.attempt_id)
    tokens = token_limit(run.stage_id)
    assert (a.reserved_tokens, a.pending_tokens) == (tokens, None)
    assert (first["tasks"][0].reserved_tokens, first["tasks"][0].pending_tokens) == (tokens, None)
    with engine.begin() as conn:
        mark_unknown(conn, p, lease.attempt_id)
        conn.execute(
            insert(t.attempt).values(
                project_id=p,
                request_id=r,
                stage_run_id=run.id,
                id="seeded",
                generation=2,
                policy_epoch=0,
                reserved_tokens=3,
            )
        )
    second, new_count = view()
    assert count == new_count
    assert (second["tasks"][0].reserved_tokens, second["tasks"][0].pending_tokens) == (3, tokens)


def test_cancel_preserves_seed_columns_for_reserved_attempt(engine, model_case):
    from aegisflow.api.controls import _cancel_remaining

    p, r, run, _ = model_case()
    with engine.begin() as conn:
        lease = claim(conn, p, run.id, "worker", policy=POLICY)
        assert isinstance(lease, Lease)
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.id == lease.attempt_id)
            .values(reserved_tokens=7, pending_tokens=9)
        )
        request = conn.execute(select(t.request).where(t.request.c.id == r)).one()
        _cancel_remaining(conn, request, datetime.now(UTC))
        row = conn.execute(select(t.attempt).where(t.attempt.c.id == lease.attempt_id)).one()
        assert (row.reserved_tokens, row.pending_tokens) == (7, 9)
        assert conn.scalar(select(t.reservation.c.status)) == "held"


def test_real_conflicting_receipts_keep_stage_result(engine, model_case):
    case = model_case()

    class Conflicting:
        def run(self, data, output, stop):
            result = FakeAdapter(REGISTRY).run(data, output, stop)
            receipt = result.receipts[0]
            return result.model_copy(
                update={"receipts": (receipt, receipt.model_copy(update={"input_total": 101}))}
            )

    assert execute(engine, case, Conflicting()) == "accepted"
    assert reservation(engine, case[2]).status == "pending"
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.usage_record)) == 0


def test_clearly_refused_claim_creates_no_funds(engine, model_case):
    p, r, run, _ = model_case()
    with engine.begin() as conn:
        conn.execute(update(t.request).where(t.request.c.id == r).values(status="paused"))
        assert claim(conn, p, run.id, "worker", policy=POLICY) == NotClaimed(reason="paused")
        assert conn.scalar(select(func.count()).select_from(t.budget_fund)) == 0


def test_crash_after_settlement_recovery_does_not_recharge(engine, model_case, monkeypatch):
    from aegisflow.orchestration import execute as module
    from aegisflow.orchestration.recovery import Observations, recover, scan_expired

    case = model_case()

    class Crash(BaseException):
        pass

    def crash(*args, **kwargs):
        assert reservation(engine, case[2]).status == "settled"
        raise Crash()

    with monkeypatch.context() as patch:
        patch.setattr(module, "accept", crash)
        with pytest.raises(Crash):
            execute(engine, case)
    original = reservation(engine, case[2])
    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.id == original.attempt_id)
            .values(lease_expires_at=now - timedelta(seconds=1))
        )
        (expired,) = scan_expired(conn, now=now)

    def clear(_):
        return Observations(process="stopped", external="clear")

    assert recover(engine, expired, clear, registry=REGISTRY, policy=POLICY, now=now).action == "requeued"
    assert recover(engine, expired, clear, registry=REGISTRY, policy=POLICY, now=now).action == "nothing"
    assert reservation(engine, case[2]).status == "settled"
    with engine.begin() as conn:
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == case[2].id).values(not_before=None))
    assert execute(engine, case) == "accepted"
    with engine.connect() as conn:
        funds = conn.execute(select(t.budget_fund).where(t.budget_fund.c.scope == "request")).one()
        assert (funds.spent_tokens, funds.held_tokens) == (232, 0)
        assert conn.scalar(select(func.count()).select_from(t.reservation)) == 2


@pytest.mark.parametrize("mode", ["inline", "service"])
def test_budget_policy_reaches_worker_entry_points(engine, model_case, database_url, mode):
    import signal

    from aegisflow.orchestration.worker import WorkerService

    p, r, _, store = model_case()
    budget = BudgetPolicy(global_day_tokens=1)
    adapter = FakeAdapter(REGISTRY)
    if mode == "inline":
        run_until_idle(engine, store, adapter, REGISTRY, POLICY, budget=budget)
    else:
        before = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
        try:
            WorkerService(engine, store, adapter, REGISTRY, POLICY, database_url, budget=budget).run(True)
        finally:
            for signum, handler in before.items():
                signal.signal(signum, handler)
    with engine.connect() as conn:
        assert conn.scalar(select(t.request.c.blocked_reason).where(t.request.c.id == r)) == "budget"
        assert (
            conn.scalar(
                select(func.count()).select_from(t.reservation).where(t.reservation.c.project_id == p)
            )
            == 0
        )
    assert not adapter.calls


@pytest.mark.parametrize("path", ["receipt missing", "adapter raises"])
def test_ledger_failure_never_leaves_the_lease_renewing(engine, model_case, monkeypatch, path):
    from threading import enumerate as threads

    from aegisflow.orchestration import execute as module

    case = model_case()
    before = set(threads())

    def broken(*args, **kwargs):
        raise RuntimeError("ledger unavailable")

    monkeypatch.setattr(module, "unknown_attempt", broken)

    class Adapter:
        def run(self, stage_input, output_dir, stop):
            if path == "adapter raises":
                raise RuntimeError("adapter crashed")
            fake = FakeAdapter(REGISTRY, script={(stage_input.stage_id, None, 1): "no receipt"})
            return fake.run(stage_input, output_dir, stop)

    expected = "failed" if path == "adapter raises" else "accepted"
    assert execute(engine, case, Adapter()) == expected
    assert set(threads()) <= before
    assert reservation(engine, case[2]).status == "held"  # sweep_unknown đánh dấu sau


def test_incomplete_usage_books_receipt_and_keeps_reservation_pending(engine, model_case):
    case = model_case()
    fake = FakeAdapter(REGISTRY)

    class Incomplete:
        def run(self, data, output, stop):
            return fake.run(data, output, stop).model_copy(update={"usage_complete": False})

    assert execute(engine, case, Incomplete()) == "accepted"
    held = reservation(engine, case[2])
    assert held.status == "pending"
    assert 0 < held.spent_tokens < held.reserved_tokens
