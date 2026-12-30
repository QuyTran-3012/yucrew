from datetime import UTC, datetime

import pytest
from sqlalchemy import select, update

from aegisflow.db import tables as t
from aegisflow.orchestration.schedule import after_merge, schedule_next
from tests.orchestration.conftest import REGISTRY

pytest_plugins = ("tests.delivery.small_lab",)


def test_external_merge_without_receipt_schedules_nothing(db, make_project, make_request):
    project = make_project("external-merge")
    request_id = make_request(project, status="merged")
    db.execute(
        update(t.request)
        .where(t.request.c.id == request_id)
        .values(
            merge={
                "state": "merged",
                "verification": "verified",
                "receipt": None,
            }
        )
    )
    row = db.execute(select(t.request).where(t.request.c.id == request_id)).one()
    assert not after_merge(row)
    assert schedule_next(db, row, registry=REGISTRY, now=datetime.now(UTC)) == ()
    assert not db.execute(select(t.stage_run).where(t.stage_run.c.request_id == request_id)).all()


def test_verified_merge_requires_receipt(db, make_project, make_request):
    project = make_project("verified-merge")
    request_id = make_request(project, status="merged")
    db.execute(
        update(t.request)
        .where(t.request.c.id == request_id)
        .values(
            merge={
                "state": "merged",
                "verification": "verified",
                "receipt": {"record_id": "receipt"},
            }
        )
    )
    row = db.execute(select(t.request).where(t.request.c.id == request_id)).one()
    assert after_merge(row)


def merged_lab(small_lab, app, *, learning=False):
    from tests.delivery.test_base_follow import decide, gate
    from tests.workflows.test_to_merge import merge, setup_lab, watch

    lab = setup_lab(small_lab, app)
    if learning:
        lab.script["review"] = lambda data, work: {
            "verdict": "approve",
            "must_fix": [],
            "follow_up": [{"title": "Improve", "why": "Follow up"}],
        }
    request = lab.run()
    assert watch(lab)()
    assert decide(lab, request, gate(lab, request, "pr")).status_code == 200
    assert merge(lab)()
    return lab, request


def test_two_workers_create_one_run(small_lab, app):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    lab, request = merged_lab(small_lab, app, learning=True)
    barrier = Barrier(2, timeout=10)

    def schedule():
        with lab.engine.begin() as conn:
            barrier.wait()
            row = conn.execute(select(t.request).where(t.request.c.id == request.id).with_for_update()).one()
            return schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC))

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: schedule(), range(2)))
    assert sorted(map(len, results)) == [0, 1]
    with lab.engine.begin() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request.id).with_for_update()).one()
        assert schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC)) == ()


def test_failure_after_merge_ends_run(small_lab, app):
    from aegisflow.contracts.entities import ErrorKind
    from aegisflow.execution.adapter import StageResult
    from aegisflow.orchestration.execute import run_stage
    from aegisflow.orchestration.policy import EnginePolicy
    from aegisflow.orchestration.relay import _NEEDS_WORK

    class QuotaAdapter:
        def run(self, stage_input, output_dir, stop):
            return StageResult(error_kind=ErrorKind.QUOTA, model_called=False)

    lab, request = merged_lab(small_lab, app, learning=True)
    with lab.engine.begin() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request.id).with_for_update()).one()
        (run_id,) = schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC))
    assert (
        run_stage(
            lab.engine, lab.store, QuotaAdapter(), REGISTRY, EnginePolicy(), lab.project, run_id, "worker"
        )
        == "failed"
    )
    with lab.engine.begin() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request.id).with_for_update()).one()
        run = conn.execute(select(t.stage_run).where(t.stage_run.c.id == run_id)).one()
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.stage_run_id == run_id)).one()
        reservation = conn.execute(
            select(t.reservation).where(t.reservation.c.attempt_id == attempt.id)
        ).one()
        assert row.status == "merged" and row.merge["verification"] == "verified"
        assert run.status == "failed" and run.reason == "quota"
        assert not attempt.holds_write and attempt.ended_at is not None
        assert reservation.status == "settled"
        assert schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC)) == ()
        candidates = conn.execute(_NEEDS_WORK, {"limit": 100}).all()
        assert (lab.project, request.id) not in candidates


def test_expired_lease_after_merge_is_fenced_and_finished(small_lab, app):
    from aegisflow.orchestration.claim import Lease, claim, heartbeat
    from aegisflow.orchestration.policy import EnginePolicy
    from aegisflow.orchestration.recovery import ExpiredLease, Observations, recover

    lab, request = merged_lab(small_lab, app, learning=True)
    policy = EnginePolicy()
    with lab.engine.begin() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request.id).with_for_update()).one()
        (run_id,) = schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC))
    with lab.engine.begin() as conn:
        lease = claim(conn, lab.project, run_id, "worker", policy=policy)
        assert isinstance(lease, Lease)
    expired = ExpiredLease(
        **lease.model_dump(include={"project_id", "request_id", "run_id", "attempt_id", "generation"})
    )
    result = recover(
        lab.engine,
        expired,
        lambda _: Observations(process="stopped", external="clear"),
        registry=REGISTRY,
        policy=policy,
        now=lease.expires_at,
    )
    assert result.action == "finished"
    with lab.engine.begin() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
        run = conn.execute(select(t.stage_run).where(t.stage_run.c.id == run_id)).one()
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.id == lease.attempt_id)).one()
        assert row.status == "merged"
        assert run.status == "failed" and run.reason == "crash"
        assert not attempt.holds_write and attempt.ended_at is not None
        assert heartbeat(conn, lease, "worker", policy=policy, now=lease.expires_at) is None


def test_service_pause_prevents_post_merge_claim(small_lab, app):
    from sqlalchemy import insert

    from aegisflow.orchestration.claim import NotClaimed, claim
    from aegisflow.orchestration.policy import EnginePolicy

    lab, request = merged_lab(small_lab, app, learning=True)
    with lab.engine.begin() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request.id).with_for_update()).one()
        (run_id,) = schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC))
        conn.execute(insert(t.service_state).values(paused=True))
        result = claim(conn, lab.project, run_id, "worker", policy=EnginePolicy())
        assert isinstance(result, NotClaimed) and result.reason == "service_paused"
        assert conn.scalar(select(t.stage_run.c.status).where(t.stage_run.c.id == run_id)) == "queued"


def test_budget_exhaustion_finishes_only_post_merge_run(small_lab, app):
    from aegisflow.orchestration.claim import NotClaimed, claim
    from aegisflow.orchestration.policy import EnginePolicy

    lab, request = merged_lab(small_lab, app, learning=True)
    with lab.engine.begin() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request.id).with_for_update()).one()
        (run_id,) = schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC))
        conn.execute(
            update(t.budget_fund).where(t.budget_fund.c.project_id == lab.project).values(limit_tokens=1)
        )
    with lab.engine.begin() as conn:
        result = claim(conn, lab.project, run_id, "worker", policy=EnginePolicy())
        assert isinstance(result, NotClaimed) and result.reason == "budget"
        row = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
        run = conn.execute(select(t.stage_run).where(t.stage_run.c.id == run_id)).one()
        assert row.status == "merged" and row.merge["verification"] == "verified"
        assert run.status == "failed" and run.reason == "budget"
        assert schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC)) == ()


def test_inactive_receipt_cannot_start_post_merge(small_lab, app):
    lab, request = merged_lab(small_lab, app)
    with lab.engine.begin() as conn:
        receipt = conn.execute(
            select(t.system_record).where(
                t.system_record.c.request_id == request.id, t.system_record.c.kind == "merge_receipt"
            )
        ).one()
        conn.execute(
            update(t.system_record)
            .where(t.system_record.c.id == receipt.id)
            .values(payload=receipt.payload | {"active": False})
        )
        row = conn.execute(select(t.request).where(t.request.c.id == request.id).with_for_update()).one()
        assert schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC)) == ()
        assert not conn.scalar(
            select(t.stage_run.c.id).where(
                t.stage_run.c.request_id == request.id,
                t.stage_run.c.stage_id == REGISTRY.workflows[row.workflow].final.stages[-1],
            )
        )


def test_unsupported_post_merge_stage_ends_without_blocking(small_lab, app):
    lab, request = merged_lab(small_lab, app, learning=True)
    with lab.engine.begin() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request.id).with_for_update()).one()
        assert schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC), supported=frozenset()) == ()
        updated = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
        assert updated.status == "merged"
        run = conn.execute(
            select(t.stage_run).where(
                t.stage_run.c.request_id == request.id,
                t.stage_run.c.stage_id == REGISTRY.workflows[row.workflow].final.stages[-1],
            )
        ).one()
        assert run.status == "failed" and run.reason == "unsupported_stage"


def test_pre_merge_writer_cannot_be_claimed_after_merge(small_lab, app):
    from aegisflow.orchestration.claim import NotClaimed, claim
    from aegisflow.orchestration.policy import EnginePolicy

    lab, request = merged_lab(small_lab, app)
    with lab.engine.begin() as conn:
        runs = conn.execute(select(t.stage_run).where(t.stage_run.c.request_id == request.id)).all()
        writer = next(
            run
            for run in runs
            if run.status == "succeeded"
            and REGISTRY.stages[run.stage_id].write_mode != "read_only"
            and REGISTRY.stages[run.stage_id].kind != "gate"
        )
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == writer.id).values(status="queued"))
        result = claim(conn, lab.project, writer.id, "worker", policy=EnginePolicy())
        assert isinstance(result, NotClaimed) and result.reason == "gate"
        assert conn.scalar(select(t.stage_run.c.status).where(t.stage_run.c.id == writer.id)) == "queued"


def test_clean_merge_skips_learning_once(small_lab, app):
    lab, request = merged_lab(small_lab, app)
    with lab.engine.begin() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request.id).with_for_update()).one()
        assert schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC)) == ()
        row = conn.execute(select(t.request).where(t.request.c.id == request.id).with_for_update()).one()
        assert schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC)) == ()
        runs = conn.execute(
            select(t.stage_run).where(
                t.stage_run.c.request_id == request.id, t.stage_run.c.reason == "nothing_to_learn"
            )
        ).all()
        assert len(runs) == 1 and runs[0].status == "skipped"
        assert row.cursor == runs[0].step_index + 1 and row.current_stage_id is None
        assert not conn.scalar(select(t.attempt.c.id).where(t.attempt.c.stage_run_id == runs[0].id))


@pytest.mark.parametrize("history", ["quota", "moved_base"])
def test_quota_or_moved_base_alone_skips_learning(small_lab, app, history):
    lab, request = merged_lab(small_lab, app)
    with lab.engine.begin() as conn:
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.request_id == request.id).limit(1)).one()
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.id == attempt.id)
            .values(error_kind="quota" if history == "quota" else "stale_revision")
        )
        if history == "moved_base":
            conn.execute(
                update(t.stage_run).where(t.stage_run.c.id == attempt.stage_run_id).values(status="cancelled")
            )
        row = conn.execute(select(t.request).where(t.request.c.id == request.id).with_for_update()).one()
        assert schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC)) == ()
        assert (
            conn.scalar(
                select(t.stage_run.c.id).where(
                    t.stage_run.c.request_id == request.id, t.stage_run.c.reason == "nothing_to_learn"
                )
            )
            is not None
        )
