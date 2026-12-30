from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import func, insert, select, text, update

from aegisflow.db import tables as t
from aegisflow.orchestration.claim import Lease, NotClaimed, claim, fence, heartbeat
from aegisflow.orchestration.policy import EnginePolicy
from tests.orchestration.conftest import REGISTRY

POLICY = EnginePolicy()
NOW = datetime(2026, 12, 24, tzinfo=UTC)


def refused(conn, project, run, reason, *, now=None):
    tables = (t.request, t.task, t.stage_run, t.attempt, t.event)
    before = [conn.execute(select(table)).all() for table in tables]
    result = claim(conn, project, run, "w", policy=POLICY, now=now)
    assert isinstance(result, NotClaimed) and result.reason == reason
    assert [conn.execute(select(table)).all() for table in tables] == before


def test_policy_defaults_and_frozen_contract():
    assert POLICY.model_dump() == dict(
        account_ids=(),
        follow_base=False,
        subject_version=None,
        heartbeat_s=10,
        lease_ttl_s=45,
        backoff_s=5,
        worker_lost_s=60,
        unclaimed_s=300,
    )
    with pytest.raises(ValidationError):
        POLICY.heartbeat_s = 1
    with pytest.raises(ValidationError):
        EnginePolicy.model_validate({"extra": 1})


def test_claim_fields_event_and_generation(db, run_seed):
    p, r, run = run_seed(policy_epoch=7)
    lease = claim(db, p, run, "worker", policy=POLICY, now=NOW)
    assert isinstance(lease, Lease)
    attempt = db.execute(select(t.attempt)).one()
    assert (attempt.generation, attempt.policy_epoch, attempt.worker_id, attempt.holds_write) == (
        1,
        7,
        "worker",
        True,
    )
    assert attempt.heartbeat_at == NOW
    definition = REGISTRY.stages[db.scalar(select(t.stage_run.c.stage_id))]
    assert attempt.cli == (definition.cli.default if definition.kind == "llm" and definition.cli else None)
    assert lease.expires_at == NOW + timedelta(seconds=45)
    row = db.execute(select(t.stage_run)).one()
    assert (row.status, row.revision) == ("running", 2)
    event = db.execute(select(t.event)).one()
    assert event.type == "run.claimed"
    assert event.payload == {
        "actor": "worker",
        "at": NOW.isoformat(),
        "requestId": r,
        "runId": run,
        "attemptId": lease.attempt_id,
        "workerId": "worker",
    }
    db.execute(update(t.attempt).values(ended_at=NOW, holds_write=False))
    db.execute(update(t.stage_run).values(status="queued"))
    again = claim(db, p, run, "next", policy=POLICY, now=NOW)
    assert isinstance(again, Lease) and again.generation == 2


def test_claim_leaves_cli_empty_for_system_stage(db, run_seed):
    project, _, run = run_seed()
    system_stage = next(stage_id for stage_id, stage in REGISTRY.stages.items() if stage.kind != "llm")
    db.execute(update(t.stage_run).where(t.stage_run.c.id == run).values(stage_id=system_stage))
    lease = claim(db, project, run, "worker", policy=POLICY, now=NOW)
    assert isinstance(lease, Lease)
    assert db.scalar(select(t.attempt.c.cli)) is None


@pytest.mark.parametrize("status", ["planning", "running"])
def test_claim_allowed_request_status(db, run_seed, status):
    p, _, run = run_seed(status=status)
    assert isinstance(claim(db, p, run, "w", policy=POLICY), Lease)


@pytest.mark.parametrize(
    ("status", "run_status", "reason"),
    [
        ("paused", "queued", "paused"),
        ("blocked", "queued", "paused"),
        ("failed", "queued", "paused"),
        ("cancelled", "queued", "paused"),
        ("merged", "queued", "paused"),
        ("waiting_approval", "queued", "paused"),
        ("running", "running", "not_queued"),
        ("paused", "succeeded", "done"),
        ("running", "failed", "done"),
        ("running", "cancelled", "done"),
        ("running", "skipped", "done"),
        ("running", "waiting_approval", "not_queued"),
    ],
)
def test_refusal_writes_nothing(db, run_seed, status, run_status, reason):
    p, _, run = run_seed(status=status, run_status=run_status)
    before = db.execute(select(t.stage_run)).one()
    refused(db, p, run, reason)
    assert db.execute(select(t.stage_run)).one() == before
    assert db.scalar(select(func.count()).select_from(t.attempt)) == 0
    assert db.scalar(select(func.count()).select_from(t.event)) == 0


def test_missing_service_pause_backoff_and_busy(db, run_seed):
    p, r, run = run_seed()
    _, _, second = run_seed(request=r, project=p)
    assert claim(db, "other", run, "w", policy=POLICY) == NotClaimed(reason="missing")
    assert claim(db, p, "missing", "w", policy=POLICY) == NotClaimed(reason="missing")
    db.execute(insert(t.service_state).values(paused=True))
    refused(db, p, run, "service_paused")
    db.execute(update(t.service_state).values(paused=False))
    db.execute(
        update(t.stage_run).where(t.stage_run.c.id == run).values(not_before=NOW + timedelta(seconds=1))
    )
    refused(db, p, run, "backoff", now=NOW)
    lease = claim(db, p, run, "w", policy=POLICY, now=NOW + timedelta(seconds=1))
    assert isinstance(lease, Lease)
    refused(db, p, second, "busy", now=NOW)


@pytest.mark.parametrize("delta", [44, 45, 46])
def test_heartbeat_expiry_boundary(db, run_seed, delta):
    p, _, run = run_seed()
    lease = claim(db, p, run, "w", policy=POLICY, now=NOW)
    assert isinstance(lease, Lease)
    at = NOW + timedelta(seconds=delta)
    result = heartbeat(db, lease, "w", policy=POLICY, now=at)
    assert result == (at + timedelta(seconds=45) if delta < 45 else None)
    row = db.execute(select(t.attempt)).one()
    assert row.heartbeat_at == (at if delta < 45 else NOW)
    assert row.lease_expires_at == (result or lease.expires_at)


@pytest.mark.parametrize(
    "fault",
    [
        "worker",
        "generation",
        "epoch",
        "ended",
        "revoked",
        "request_epoch",
        "cancelled",
        "blocked",
        "failed",
        "run",
        "attempt",
        "request",
        "project",
    ],
)
def test_heartbeat_and_fence_reject_lost_authority(db, run_seed, fault):
    p, _, run = run_seed()
    lease = claim(db, p, run, "w", policy=POLICY, now=NOW)
    assert isinstance(lease, Lease)
    worker = "other" if fault == "worker" else "w"
    if fault in ("generation", "epoch", "attempt", "request", "project"):
        key = {
            "epoch": "policy_epoch",
            "attempt": "attempt_id",
            "request": "request_id",
            "project": "project_id",
        }.get(fault, fault)
        lease = lease.model_copy(update={key: 99 if fault in ("epoch", "generation") else "missing"})
    elif fault in ("ended", "revoked"):
        db.execute(update(t.attempt).values(holds_write=False, ended_at=NOW if fault == "ended" else None))
    elif fault == "request_epoch":
        db.execute(update(t.request).values(policy_epoch=1))
    elif fault in ("cancelled", "blocked", "failed"):
        db.execute(update(t.request).values(status=fault))
    elif fault == "run":
        db.execute(update(t.stage_run).values(status="cancelled"))
    assert heartbeat(db, lease, worker, policy=POLICY, now=NOW) is None
    if fault != "worker":
        assert fence(db, lease, now=NOW) is None


def test_pause_preserves_fence_and_heartbeat(db, run_seed):
    p, _, run = run_seed()
    lease = claim(db, p, run, "w", policy=POLICY, now=NOW)
    assert isinstance(lease, Lease)
    db.execute(update(t.request).values(status="paused"))
    row = fence(db, lease, now=NOW)
    assert row is not None and row.id == run
    assert heartbeat(db, lease, "w", policy=POLICY, now=NOW) == lease.expires_at
    assert fence(db, lease, now=lease.expires_at) is None


def test_database_clock_after_lock(db, run_seed):
    p, _, run = run_seed()
    before = db.scalar(select(func.clock_timestamp()))
    lease = claim(db, p, run, "w", policy=POLICY)
    after = db.scalar(select(func.clock_timestamp()))
    assert isinstance(lease, Lease)
    assert before + timedelta(seconds=45) <= lease.expires_at <= after + timedelta(seconds=45)
    renewed = heartbeat(db, lease, "w", policy=POLICY)
    assert renewed is not None and renewed >= lease.expires_at


def test_task_dependencies_gate_and_task_transition(db, task_run_seed):
    p, _, run, task, dependency = task_run_seed(db)
    refused(db, p, run, "gate")
    task_run_seed.approve(db)
    db.execute(update(t.approval).values(active=False))
    refused(db, p, run, "gate")
    db.execute(update(t.approval).values(active=True, decision="rejected"))
    refused(db, p, run, "gate")
    db.execute(update(t.approval).values(decision="approved"))
    refused(db, p, run, "dependency")
    latest = db.execute(select(t.plan)).one()._mapping
    db.execute(
        insert(t.plan).values(
            **(
                dict(latest)
                | {
                    "version": 2,
                    "payload": {
                        "tasks": [
                            dict(key="MISSING", depends_on=[]),
                            dict(key="TARGET", depends_on=["MISSING"]),
                        ]
                    },
                }
            )
        )
    )
    refused(db, p, run, "gate")
    # Bản mới cần duyệt riêng trước khi xét phụ thuộc của nó.
    previous = db.execute(select(t.approval)).one()
    gate_run = dict(
        db.execute(select(t.stage_run).where(t.stage_run.c.id == previous.gate_run_id)).one()._mapping
    )
    gate_run.pop("seq")
    gate_id = uuid4().hex
    db.execute(insert(t.stage_run).values(gate_run | {"id": gate_id, "run_no": gate_run["run_no"] + 1}))
    gate = dict(db.execute(select(t.gate)).one()._mapping)
    db.execute(insert(t.gate).values(gate | {"gate_run_id": gate_id, "target_revision": 2}))
    db.execute(
        insert(t.approval).values(
            dict(previous._mapping)
            | {
                "id": uuid4().hex,
                "gate_run_id": gate_id,
                "revision": 2,
            }
        )
    )
    db.execute(update(t.task).where(t.task.c.id == dependency).values(status="completed"))
    refused(db, p, run, "dependency")
    db.execute(update(t.plan).where(t.plan.c.version == 2).values(payload=latest["payload"]))
    assert isinstance(claim(db, p, run, "w", policy=POLICY), Lease)
    row = db.execute(select(t.task).where(t.task.c.id == task)).one()
    assert (row.status, row.revision) == ("running", 2)


@pytest.mark.parametrize("case", ["same_run", "same_request", "different_requests", "cancel", "pause"])
def test_claim_races_twenty_rounds(engine, db, run_seed, case):
    for _ in range(20):
        p, r, run = run_seed()
        other = run
        if case == "same_request":
            _, _, other = run_seed(project=p, request=r)
        elif case == "different_requests":
            _, _, other = run_seed(project=p)
        barrier = Barrier(2, timeout=10)

        def race(index, barrier=barrier, p=p, r=r, run=run, other=other):
            with engine.begin() as conn:
                conn.execute(text("SET LOCAL lock_timeout = '5s'"))
                barrier.wait()
                if index == 1 and case in ("cancel", "pause"):
                    row = conn.execute(select(t.request).where(t.request.c.id == r).with_for_update()).one()
                    conn.execute(
                        update(t.request)
                        .where(t.request.c.id == r)
                        .values(
                            status="cancelled" if case == "cancel" else "paused",
                            policy_epoch=row.policy_epoch + (case == "cancel"),
                            revision=row.revision + 1,
                        )
                    )
                    if case == "cancel":
                        conn.execute(
                            update(t.stage_run)
                            .where(t.stage_run.c.request_id == r)
                            .values(status="cancelled", revision=t.stage_run.c.revision + 1)
                        )
                        conn.execute(
                            update(t.attempt).where(t.attempt.c.request_id == r).values(holds_write=False)
                        )
                    return None
                return claim(conn, p, run if index == 0 else other, f"w{index}", policy=POLICY)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(race, (0, 1)))
        with engine.connect() as conn:
            runs = conn.execute(select(t.stage_run).where(t.stage_run.c.id.in_((run, other)))).all()
            attempts = conn.execute(select(t.attempt).where(t.attempt.c.stage_run_id.in_((run, other)))).all()
            winners = [result for result in results if isinstance(result, Lease)]
            if case in ("cancel", "pause"):
                assert results[1] is None
                assert isinstance(results[0], Lease) or (
                    isinstance(results[0], NotClaimed) and results[0].reason in ("paused", "done")
                )
                assert len(attempts) == len(winners)
                assert conn.scalar(select(t.request.c.status).where(t.request.c.id == r)) == (
                    "cancelled" if case == "cancel" else "paused"
                )
                assert runs[0].status == (
                    "cancelled" if case == "cancel" else "running" if winners else "queued"
                )
                assert sum(a.holds_write for a in attempts) == (len(winners) if case == "pause" else 0)
            else:
                expected = 2 if case == "different_requests" else 1
                assert len(winners) == len(attempts) == expected
                assert sum(a.holds_write for a in attempts) == expected
                assert sum(row.status == "running" for row in runs) == expected
                if expected == 1:
                    loser = next(result for result in results if isinstance(result, NotClaimed))
                    assert loser.reason == ("not_queued" if case == "same_run" else "busy")
            events = conn.execute(select(t.event).where(t.event.c.project_id == p)).all()
            assert {e.payload["attemptId"] for e in events if e.type == "run.claimed"} == {
                a.id for a in attempts
            }
            for row in runs:
                won = any(w.run_id == row.id for w in winners)
                if case not in ("cancel", "pause"):
                    assert (row.status, row.revision) == (("running", 2) if won else ("queued", 1))
            for winner in winners:
                attempt = next(a for a in attempts if a.id == winner.attempt_id)
                assert attempt.worker_id == f"w{results.index(winner)}"
                assert attempt.generation == 1
                assert attempt.policy_epoch == winner.policy_epoch == 0
                if case == "cancel":
                    assert fence(conn, winner) is None
                elif case == "pause":
                    assert fence(conn, winner) is not None


def test_refusal_precedence(db, run_seed):
    p, _, run = run_seed(status="paused", run_status="running")
    db.execute(insert(t.service_state).values(paused=True))
    refused(db, p, run, "service_paused")
    db.execute(update(t.stage_run).values(status="succeeded"))
    refused(db, p, run, "done")
    db.execute(update(t.service_state).values(paused=False))
    db.execute(update(t.stage_run).values(status="running", not_before=NOW + timedelta(days=1)))
    refused(db, p, run, "paused", now=NOW)
    db.execute(update(t.request).values(status="running"))
    refused(db, p, run, "not_queued", now=NOW)
    db.execute(update(t.stage_run).values(status="queued"))
    refused(db, p, run, "backoff", now=NOW)


def test_disk_low_refuses_without_changes(db, run_seed):
    p, _, run = run_seed()
    before = db.execute(select(t.stage_run)).all()
    result = claim(db, p, run, "w", policy=POLICY, disk_low=True)
    assert isinstance(result, NotClaimed) and result.reason == "disk_low"
    assert db.execute(select(t.stage_run)).all() == before
    assert db.scalar(select(func.count()).select_from(t.reservation)) == 0
    assert isinstance(claim(db, p, run, "w", policy=POLICY), Lease)
