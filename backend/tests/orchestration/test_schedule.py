import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import insert, select, update

from aegisflow.api.decisions import request_steps
from aegisflow.db import tables
from aegisflow.db.tables import request
from aegisflow.orchestration.registry import load_registry
from aegisflow.orchestration.schedule import block_request, schedule_next


def test_paused_request_does_not_schedule(db, make_project, make_request):
    project = make_project("schedule")
    request_id = make_request(project, status="paused")
    row = db.execute(select(request).where(request.c.project_id == project, request.c.id == request_id)).one()
    assert (
        schedule_next(
            db, row, registry=load_registry(Path(__file__).resolve().parents[3]), now=datetime.now(UTC)
        )
        == ()
    )


def test_unsupported_stage_blocks_request(db, make_project, make_request):

    project = make_project("unsupported")
    request_id = make_request(project)
    row = db.execute(select(request).where(request.c.project_id == project, request.c.id == request_id)).one()
    assert (
        schedule_next(
            db,
            row,
            registry=load_registry(Path(__file__).resolve().parents[3]),
            now=datetime.now(UTC),
            supported=frozenset(),
        )
        == ()
    )
    row = db.execute(select(request).where(request.c.project_id == project, request.c.id == request_id)).one()
    assert row.status == "blocked"
    assert row.blocked_reason == "unsupported_stage"
    assert row.policy_epoch == 1


def test_scheduling_twice_creates_one_run(db, make_project, make_request):
    from aegisflow.db.tables import stage_run

    project = make_project("once")
    request_id = make_request(project)
    row = db.execute(select(request).where(request.c.project_id == project, request.c.id == request_id)).one()
    registry = load_registry(Path(__file__).resolve().parents[3])
    first = schedule_next(db, row, registry=registry, now=datetime.now(UTC))
    row = db.execute(select(request).where(request.c.project_id == project, request.c.id == request_id)).one()
    assert len(first) == 1
    assert schedule_next(db, row, registry=registry, now=datetime.now(UTC)) == ()
    assert len(db.execute(select(stage_run).where(stage_run.c.request_id == request_id)).all()) == 1


def test_block_preserves_decided_approval(db, make_project, seed_gate, owner):
    from uuid import uuid4

    from sqlalchemy import insert, update

    from aegisflow.db.tables import approval, gate, stage_run
    from aegisflow.orchestration.schedule import block_request

    project = make_project("approval")
    seeded = seed_gate(project)
    db.execute(
        insert(approval).values(
            project_id=project,
            id=uuid4().hex,
            request_id=seeded.request_id,
            gate_run_id=seeded.gate_run_id,
            gate="plan",
            target_id=seeded.request_id,
            revision=1,
            digest=seeded.digest,
            decision="approved",
            actor_id=owner,
        )
    )
    db.execute(update(stage_run).where(stage_run.c.id == seeded.gate_run_id).values(status="succeeded"))
    db.execute(update(request).where(request.c.id == seeded.request_id).values(status="running"))
    row = db.execute(select(request).where(request.c.id == seeded.request_id)).one()
    before = db.execute(select(gate).where(gate.c.gate_run_id == seeded.gate_run_id)).one()
    block_request(db, row, "input_missing", datetime.now(UTC))
    after = db.execute(select(gate).where(gate.c.gate_run_id == seeded.gate_run_id)).one()
    assert db.scalar(select(approval.c.active).where(approval.c.gate_run_id == seeded.gate_run_id)) is True
    assert (after.revision, after.closed_at, after.closed_reason) == (
        before.revision,
        before.closed_at,
        before.closed_reason,
    )


@pytest.mark.parametrize(
    "status,draft",
    [(s, False) for s in ("paused", "blocked", "failed", "cancelled", "merged")] + [("planning", True)],
)
def test_inactive_requests_create_no_runs(db, make_project, make_request, status, draft):
    project = make_project("inactive")
    request_id = make_request(project, status=status, draft=draft)
    row = db.execute(select(request).where(request.c.id == request_id)).one()
    assert (
        schedule_next(
            db, row, registry=load_registry(Path(__file__).resolve().parents[3]), now=datetime.now(UTC)
        )
        == ()
    )
    assert db.execute(select(tables.stage_run).where(tables.stage_run.c.request_id == request_id)).all() == []
    assert db.execute(select(tables.outbox).where(tables.outbox.c.project_id == project)).all() == []


def test_open_undecided_gate_prevents_scheduling(db, make_project, seed_gate):
    seeded = seed_gate(make_project("gate-busy"))
    row = db.execute(select(request).where(request.c.id == seeded.request_id)).one()
    before = db.execute(select(tables.stage_run).where(tables.stage_run.c.request_id == row.id)).all()
    assert (
        schedule_next(
            db, row, registry=load_registry(Path(__file__).resolve().parents[3]), now=datetime.now(UTC)
        )
        == ()
    )
    assert db.execute(select(tables.stage_run).where(tables.stage_run.c.request_id == row.id)).all() == before
    assert db.execute(select(tables.outbox).where(tables.outbox.c.project_id == row.project_id)).all() == []


def test_block_running_attempt_releases_writer_and_reserves(db, make_project, seed_gate):
    seeded = seed_gate(make_project("writer"))
    now = datetime.now(UTC)
    run_id = uuid4().hex
    db.execute(
        update(tables.stage_run).where(tables.stage_run.c.id == seeded.gate_run_id).values(status="succeeded")
    )
    db.execute(update(request).where(request.c.id == seeded.request_id).values(status="running"))
    db.execute(
        insert(tables.stage_run).values(
            project_id=seeded.project_id,
            id=run_id,
            request_id=seeded.request_id,
            task_id=seeded.task_ids["TASK-1"],
            stage_id=load_registry(Path(__file__).resolve().parents[3]).workflows["feature"].per_task[0],
            scope="task",
            revision=1,
            status="running",
        )
    )
    db.execute(
        insert(tables.attempt).values(
            project_id=seeded.project_id,
            id=uuid4().hex,
            stage_run_id=run_id,
            request_id=seeded.request_id,
            generation=1,
            policy_epoch=0,
            holds_write=True,
            lease_expires_at=now + timedelta(minutes=1),
            reserved_tokens=500,
        )
    )
    row = db.execute(select(request).where(request.c.id == seeded.request_id)).one()
    block_request(db, row, "input_missing", now)
    attempt = db.execute(select(tables.attempt).where(tables.attempt.c.stage_run_id == run_id)).one()
    run = db.execute(select(tables.stage_run).where(tables.stage_run.c.id == run_id)).one()
    task = db.execute(select(tables.task).where(tables.task.c.id == seeded.task_ids["TASK-1"])).one()
    changed = db.execute(select(request).where(request.c.id == seeded.request_id)).one()
    assert (attempt.ended_at, attempt.holds_write, attempt.reserved_tokens, attempt.pending_tokens) == (
        now,
        False,
        None,
        500,
    )
    assert (run.status, task.status, changed.policy_epoch) == ("cancelled", "planned", row.policy_epoch + 1)


def test_block_after_pause_keeps_previous_status(db, member_project, make_request, client, signed_in):
    from aegisflow.db.engine import etag_of

    project = member_project("paused-block")
    request_id = make_request(project, status="running")
    response = client.post(
        f"/api/v1/projects/{project}/requests/{request_id}/pause",
        json={"revision": 1},
        headers=signed_in | {"Idempotency-Key": uuid4().hex, "If-Match": etag_of(request_id, 1)},
    )
    assert response.status_code == 200
    row = db.execute(select(request).where(request.c.id == request_id)).one()
    block_request(db, row, "input_missing", datetime.now(UTC))
    row = db.execute(select(request).where(request.c.id == request_id)).one()
    assert (row.status, row.previous_status) == ("blocked", "running")


def test_concurrent_scheduling_creates_one_run_and_outbox(engine, make_project, make_request):
    project = make_project("race")
    registry = load_registry(Path(__file__).resolve().parents[3])
    for _ in range(20):
        request_id = make_request(project)
        barrier = threading.Barrier(2, timeout=10)

        def run(barrier=barrier, request_id=request_id):
            with engine.begin() as conn:
                barrier.wait()
                row = conn.execute(select(request).where(request.c.id == request_id).with_for_update()).one()
                return schedule_next(conn, row, registry=registry, now=datetime.now(UTC))

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: run(), range(2)))
        assert sorted(map(len, results)) == [0, 1]
        with engine.connect() as conn:
            runs = conn.execute(
                select(tables.stage_run).where(tables.stage_run.c.request_id == request_id)
            ).all()
            messages = conn.execute(
                select(tables.outbox).where(tables.outbox.c.payload["request_id"].as_string() == request_id)
            ).all()
            assert len(runs) == len(messages) == 1
            assert messages[0].dedupe_key == f"stage.ready:{runs[0].id}:1"


@pytest.mark.parametrize(
    "kind,source,status",
    [
        ("plan", None, "waiting_approval"),
        ("design", "design_check", "waiting_approval"),
        ("pr", "evidence", "pr_open"),
    ],
)
def test_gate_digest_and_status(db, make_project, seed_gate, add_artifact, kind, source, status):
    seeded = seed_gate(make_project("gate-kind"), workflow="ui-feature", touches_ui=True)
    if source:
        artifact_id = add_artifact(seeded, source, {})
        digest = db.scalar(select(tables.artifact.c.sha256).where(tables.artifact.c.id == artifact_id))
    else:
        digest = seeded.digest
    registry = load_registry(Path(__file__).resolve().parents[3])
    db.execute(
        update(tables.stage_run).where(tables.stage_run.c.id == seeded.gate_run_id).values(status="succeeded")
    )
    db.execute(
        update(tables.gate)
        .where(tables.gate.c.gate_run_id == seeded.gate_run_id)
        .values(closed_at=datetime.now(UTC), closed_reason="superseded")
    )
    db.execute(update(request).where(request.c.id == seeded.request_id).values(status="running"))
    row = db.execute(select(request).where(request.c.id == seeded.request_id)).one()
    workflow = registry.workflows[row.workflow]
    group = {"plan": workflow.planning, "design": workflow.design.stages, "pr": workflow.final.stages}[kind]
    stage = next(s for s in group if registry.stages[s].kind == "gate")
    index = next(i for i, step in enumerate(request_steps(db, registry, row)) if step.stage_id == stage)
    db.execute(update(request).where(request.c.id == row.id).values(cursor=index))
    row = db.execute(select(request).where(request.c.id == row.id)).one()
    assert schedule_next(db, row, registry=registry, now=datetime.now(UTC)) == ()
    gate = db.execute(
        select(tables.gate).where(
            tables.gate.c.request_id == row.id, tables.gate.c.gate_run_id != seeded.gate_run_id
        )
    ).one()
    current = db.execute(select(request).where(request.c.id == row.id)).one()
    assert (gate.kind, gate.target_revision, gate.digest, current.status) == (kind, 1, digest, status)


def test_missing_normal_input_blocks_with_name_only(db, make_project, make_request):
    project = make_project("missing-input")
    request_id = make_request(project)
    registry = load_registry(Path(__file__).resolve().parents[3])
    row = db.execute(select(request).where(request.c.id == request_id)).one()
    steps = request_steps(db, registry, row)
    index = next(
        i for i, step in enumerate(steps) if step.stage_id == registry.workflows[row.workflow].planning[1]
    )
    db.execute(update(request).where(request.c.id == row.id).values(cursor=index))
    row = db.execute(select(request).where(request.c.id == row.id)).one()
    assert schedule_next(db, row, registry=registry, now=datetime.now(UTC)) == ()
    current = db.execute(select(request).where(request.c.id == row.id)).one()
    event = db.execute(select(tables.event).where(tables.event.c.type == "request.blocked")).one()
    assert current.blocked_reason == "input_missing"
    assert event.payload.pop("at")
    assert event.payload == {
        "actor": "worker",
        "requestId": request_id,
        "reason": "input_missing",
        "input": "context_pack",
    }


def test_block_waiting_gate_then_reopen_with_next_run_number(db, make_project, seed_gate):
    seeded = seed_gate(make_project("reopen"))
    registry = load_registry(Path(__file__).resolve().parents[3])
    row = db.execute(select(request).where(request.c.id == seeded.request_id)).one()
    index = next(
        i
        for i, step in enumerate(request_steps(db, registry, row))
        if step.stage_id
        == db.scalar(select(tables.stage_run.c.stage_id).where(tables.stage_run.c.id == seeded.gate_run_id))
    )
    db.execute(
        update(tables.stage_run)
        .where(tables.stage_run.c.id == seeded.gate_run_id)
        .values(step_index=index, run_no=1, plan_version=1)
    )
    db.execute(update(request).where(request.c.id == row.id).values(cursor=index))
    row = db.execute(select(request).where(request.c.id == row.id)).one()
    block_request(db, row, "input_missing", datetime.now(UTC))
    gate = db.execute(select(tables.gate).where(tables.gate.c.gate_run_id == seeded.gate_run_id)).one()
    run = db.execute(select(tables.stage_run).where(tables.stage_run.c.id == seeded.gate_run_id)).one()
    assert (gate.closed_reason, gate.revision, run.status) == ("superseded", 2, "cancelled")
    db.execute(update(request).where(request.c.id == row.id).values(status="running"))
    row = db.execute(select(request).where(request.c.id == row.id)).one()
    assert schedule_next(db, row, registry=registry, now=datetime.now(UTC)) == ()
    runs = db.execute(
        select(tables.stage_run)
        .where(tables.stage_run.c.request_id == row.id, tables.stage_run.c.step_index == index)
        .order_by(tables.stage_run.c.run_no)
    ).all()
    assert [(r.run_no, r.status) for r in runs] == [(1, "cancelled"), (2, "waiting_approval")]


@pytest.mark.parametrize("kind,source", [("design", "design_check"), ("pr", "evidence")])
def test_gate_missing_digest_blocks(db, make_project, seed_gate, kind, source):
    seeded = seed_gate(make_project("missing-digest"), workflow="ui-feature", touches_ui=True)
    registry = load_registry(Path(__file__).resolve().parents[3])
    db.execute(
        update(tables.stage_run).where(tables.stage_run.c.id == seeded.gate_run_id).values(status="succeeded")
    )
    db.execute(
        update(tables.gate)
        .where(tables.gate.c.gate_run_id == seeded.gate_run_id)
        .values(closed_at=datetime.now(UTC), closed_reason="superseded")
    )
    db.execute(update(request).where(request.c.id == seeded.request_id).values(status="running"))
    row = db.execute(select(request).where(request.c.id == seeded.request_id)).one()
    workflow = registry.workflows[row.workflow]
    group = workflow.design.stages if kind == "design" else workflow.final.stages
    target = next(s for s in group if registry.stages[s].kind == "gate")
    index = next(i for i, step in enumerate(request_steps(db, registry, row)) if step.stage_id == target)
    db.execute(update(request).where(request.c.id == row.id).values(cursor=index))
    row = db.execute(select(request).where(request.c.id == row.id)).one()
    assert (
        db.scalar(
            select(tables.artifact.c.id).where(
                tables.artifact.c.request_id == row.id, tables.artifact.c.kind == source
            )
        )
        is None
    )
    assert schedule_next(db, row, registry=registry, now=datetime.now(UTC)) == ()
    current = db.execute(select(request).where(request.c.id == row.id)).one()
    assert (current.status, current.blocked_reason) == ("blocked", "input_missing")


@pytest.mark.parametrize("choice", [None, "skip"])
def test_feature_walk_two_dependent_tasks_to_pr_gate(
    db, make_project, seed_gate, add_artifact, owner, choice
):
    from aegisflow.contracts.base import digest_of
    from tests.manager.test_refine import plan as make_plan
    from tests.manager.test_refine import task as make_task

    seeded = seed_gate(
        make_project("walk"),
        workflow="feature",
        tasks={"TASK-1": [], "TASK-2": ["TASK-1"]},
        touches_backend=True,
    )
    for kind in (
        "context_pack",
        "acceptance",
        "diff",
        "evidence",
        "handoff",
        "verify",
        "security",
        "review",
    ):
        add_artifact(seeded, kind, None)
    value = make_plan(make_task("TASK-1"), make_task("TASK-2", depends_on=("TASK-1",)))
    value = value.model_copy(update={"workflow": "feature"})
    value = value.model_copy(update={"digest": digest_of(value, {"digest"})})
    db.execute(
        update(tables.plan)
        .where(tables.plan.c.request_id == seeded.request_id)
        .values(payload=value.model_dump(mode="json"), digest=value.digest)
    )
    db.execute(update(request).where(request.c.id == seeded.request_id).values(base_sha=value.base_sha))
    registry = load_registry(Path(__file__).resolve().parents[3])
    w = registry.workflows["feature"]
    db.execute(
        update(tables.stage_run).where(tables.stage_run.c.id == seeded.gate_run_id).values(status="succeeded")
    )
    db.execute(
        update(tables.gate)
        .where(tables.gate.c.gate_run_id == seeded.gate_run_id)
        .values(closed_at=datetime.now(UTC), closed_reason="superseded")
    )
    db.execute(
        update(request)
        .where(request.c.id == seeded.request_id)
        .values(status="planning", cursor=0, design_choice=choice, design_scope="none" if choice else None)
    )
    expected: list[tuple[str, str | None, str, str | None]] = [
        ("context_pack", None, "queued", None),
        ("intake", None, "queued", None),
    ]
    if choice:
        expected.append(("system_design", None, "skipped", "condition false: request.needs_system_design"))
        expected.append(
            ("system_design_review", None, "skipped", "condition false: request.needs_design_review")
        )
    expected += [("plan", None, "queued", None), ("gate_plan", None, "waiting_approval", None)]
    expected += [(s, None, "skipped", "condition false: request.needs_design") for s in w.design.stages]
    expected += [
        (w.per_task[0], "TASK-1", "queued", None),
        (w.per_task[1], "TASK-1", "queued", None),
        (w.per_task[0], "TASK-2", "queued", None),
        (w.per_task[1], "TASK-2", "queued", None),
        (w.final.stages[0], None, "queued", None),
        (w.final.stages[1], None, "skipped", "condition false: request.touches_ui"),
        (w.final.stages[2], None, "queued", None),
        (w.final.stages[3], None, "queued", None),
        (w.final.stages[4], None, "queued", None),
        (w.final.stages[5], None, "waiting_approval", None),
    ]
    recorded = []
    runs = db.execute(
        select(tables.stage_run).where(
            tables.stage_run.c.request_id == seeded.request_id, tables.stage_run.c.step_index.is_not(None)
        )
    ).all()
    for _ in range(20):
        row = db.execute(select(request).where(request.c.id == seeded.request_id)).one()
        schedule_next(db, row, registry=registry, now=datetime.now(UTC))
        runs = db.execute(
            select(tables.stage_run)
            .where(tables.stage_run.c.request_id == row.id, tables.stage_run.c.step_index.is_not(None))
            .order_by(tables.stage_run.c.step_index)
        ).all()
        for run in runs[len(recorded) :]:
            key = next((k for k, value in seeded.task_ids.items() if value == run.task_id), None)
            recorded.append((run.stage_id, key, run.status, run.reason))
        current = runs[-1]
        if current.stage_id == w.final.stages[5]:
            break
        db.execute(
            update(tables.stage_run).where(tables.stage_run.c.id == current.id).values(status="succeeded")
        )
        if current.status == "waiting_approval":
            current_gate = db.execute(
                select(tables.gate).where(tables.gate.c.gate_run_id == current.id)
            ).one()
            db.execute(
                insert(tables.approval).values(
                    project_id=seeded.project_id,
                    id=uuid4().hex,
                    request_id=seeded.request_id,
                    gate_run_id=current.id,
                    gate="plan",
                    target_id=seeded.request_id,
                    revision=current_gate.target_revision,
                    digest=current_gate.digest,
                    design_bundle=current_gate.design_bundle,
                    decision="approved",
                    actor_id=owner,
                )
            )
            db.execute(
                update(tables.gate)
                .where(tables.gate.c.gate_run_id == current.id)
                .values(closed_at=datetime.now(UTC), closed_reason="superseded")
            )
        db.execute(
            update(request)
            .where(request.c.id == row.id)
            .values(cursor=current.step_index + 1, status="running")
        )
    assert recorded == expected
    assert [(r.step_index, r.run_no, r.plan_version) for r in runs] == [
        (i, 1, 1) for i in range(len(expected))
    ]
    messages = db.execute(
        select(tables.outbox)
        .where(tables.outbox.c.project_id == seeded.project_id)
        .order_by(tables.outbox.c.id)
    ).all()
    queued = [r for r, e in zip(runs, expected, strict=True) if e[2] == "queued"]
    assert [(m.topic, m.dedupe_key, m.payload) for m in messages] == [
        (
            "stage.ready",
            f"stage.ready:{r.id}:1",
            {"run_id": r.id, "request_id": seeded.request_id, "generation": 1},
        )
        for r in queued
    ]


def test_plan_gate_without_plan_blocks(db, make_project, make_request):
    project = make_project("missing-plan")
    request_id = make_request(project, status="running")
    registry = load_registry(Path(__file__).resolve().parents[3])
    row = db.execute(select(request).where(request.c.id == request_id)).one()
    gate_stage = registry.workflows[row.workflow].planning[-1]
    index = next(i for i, step in enumerate(request_steps(db, registry, row)) if step.stage_id == gate_stage)
    db.execute(update(request).where(request.c.id == request_id).values(cursor=index))
    row = db.execute(select(request).where(request.c.id == request_id)).one()
    assert schedule_next(db, row, registry=registry, now=datetime.now(UTC)) == ()
    row = db.execute(select(request).where(request.c.id == request_id)).one()
    assert (row.status, row.blocked_reason) == ("blocked", "input_missing")
