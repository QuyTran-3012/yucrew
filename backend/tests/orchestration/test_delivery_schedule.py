from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import insert, select, update

from aegisflow.api.decisions import request_steps
from aegisflow.db import tables as t
from aegisflow.events import append_event
from aegisflow.orchestration.registry import load_registry
from aegisflow.orchestration.schedule import schedule_next


@pytest.mark.parametrize("initial_status", ["running", "pr_open"])
def test_confirmed_delivery_opens_one_pr_gate(db, make_project, seed_gate, add_artifact, initial_status):
    project = make_project("delivery-schedule")
    seed = seed_gate(project, head_sha="b" * 40)
    add_artifact(seed, "evidence", {}, sha256="c" * 64, head_sha="b" * 40)
    db.execute(update(t.stage_run).where(t.stage_run.c.id == seed.gate_run_id).values(status="succeeded"))
    db.execute(
        update(t.gate)
        .where(t.gate.c.gate_run_id == seed.gate_run_id)
        .values(closed_at=datetime.now(UTC), closed_reason="superseded")
    )
    db.execute(update(t.request).where(t.request.c.id == seed.request_id).values(status=initial_status))
    row = db.execute(select(t.request).where(t.request.c.id == seed.request_id)).one()
    registry = load_registry(Path(__file__).resolve().parents[3])
    final = registry.workflows[row.workflow].final.stages
    stage = next(s for s in final if registry.stages[s].kind == "gate")
    index = next(i for i, step in enumerate(request_steps(db, registry, row)) if step.stage_id == stage)
    db.execute(update(t.request).where(t.request.c.id == row.id).values(cursor=index))
    db.execute(
        insert(t.external_operation).values(
            project_id=project,
            id=uuid4().hex,
            request_id=row.id,
            kind="pull_request",
            status="confirmed",
            head_sha=row.head_sha,
            receipt={"number": 7},
        )
    )
    row = db.execute(select(t.request).where(t.request.c.id == row.id)).one()
    if initial_status == "pr_open":
        append_event(
            db,
            project,
            "delivery.draft_ready",
            {
                "actor": "worker",
                "at": datetime.now(UTC).isoformat(),
                "requestId": row.id,
                "number": 7,
                "headSha": row.head_sha,
            },
            actor_id=None,
        )
    before = db.scalar(select(t.stage_run.c.seq).order_by(t.stage_run.c.seq.desc()).limit(1))
    assert schedule_next(db, row, registry=registry, now=datetime.now(UTC)) == ()
    row = db.execute(select(t.request).where(t.request.c.id == row.id)).one()
    assert (row.status, row.cursor, row.current_stage_id) == ("pr_open", index, stage)
    assert db.scalar(select(t.stage_run.c.seq).order_by(t.stage_run.c.seq.desc()).limit(1)) > before
    assert schedule_next(db, row, registry=registry, now=datetime.now(UTC)) == ()
    events = db.execute(
        select(t.event).where(t.event.c.project_id == project, t.event.c.type == "delivery.draft_ready")
    ).all()
    assert len(events) == 1
    payload = dict(events[0].payload)
    assert datetime.fromisoformat(payload.pop("at")).tzinfo is not None
    assert payload == {"actor": "worker", "requestId": row.id, "number": 7, "headSha": row.head_sha}
    gates = db.execute(
        select(t.gate).where(t.gate.c.request_id == row.id, t.gate.c.closed_at.is_(None))
    ).all()
    assert len(gates) == 1 and gates[0].digest == "c" * 64
    assert db.execute(select(t.outbox).where(t.outbox.c.project_id == project)).all() == []
