from datetime import UTC, datetime

from sqlalchemy import select, update

from aegisflow.api.decisions import request_steps
from aegisflow.db import tables as t
from aegisflow.orchestration.base_cycle import BaseCycle
from aegisflow.orchestration.relay import redeliver
from aegisflow.orchestration.schedule import first_final, schedule_next
from tests.orchestration.conftest import REGISTRY


def test_outdated_base_holds_first_final_and_is_candidate(small_lab, engine):
    lab = small_lab
    request = lab.create()
    with engine.begin() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
        steps = request_steps(conn, REGISTRY, row)
        final = REGISTRY.workflows[row.workflow].final.stages
        index = first_final(steps, len(final))
        conn.execute(update(t.stage_run).where(t.stage_run.c.request_id == row.id).values(status="cancelled"))
        conn.execute(
            update(t.request)
            .where(t.request.c.id == row.id)
            .values(status="running", cursor=index, base_sha="a" * 40, current_stage_id=None)
        )
        row = conn.execute(select(t.request).where(t.request.c.id == row.id)).one()
        assert schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC), follow_base=True) == ()
        held = conn.execute(select(t.request).where(t.request.c.id == row.id)).one()
        assert (held.status, held.cursor, held.current_stage_id) == ("running", index, None)
    cycle = BaseCycle(engine, lab.settings, transport_for=lambda _: lab.transport)
    assert any(candidate.request_id == request.id for candidate in cycle.candidates())


def test_redelivery_preserves_hold_and_pause_removes_candidate(small_lab, engine):
    lab = small_lab
    request = lab.create()
    with engine.begin() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
        steps = request_steps(conn, REGISTRY, row)
        final = REGISTRY.workflows[row.workflow].final.stages
        index = first_final(steps, len(final))
        conn.execute(update(t.stage_run).where(t.stage_run.c.request_id == row.id).values(status="cancelled"))
        conn.execute(
            update(t.request)
            .where(t.request.c.id == row.id)
            .values(status="running", cursor=index, base_sha="a" * 40, current_stage_id=None)
        )
    redeliver(engine, REGISTRY, follow_base=True)
    with engine.begin() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
        assert (row.status, row.cursor, row.current_stage_id) == ("running", index, None)
        assert not conn.scalar(
            select(t.stage_run.c.id).where(
                t.stage_run.c.request_id == row.id, t.stage_run.c.status.in_(("queued", "running"))
            )
        )
        conn.execute(update(t.request).where(t.request.c.id == row.id).values(status="paused"))
    cycle = BaseCycle(engine, lab.settings, transport_for=lambda _: lab.transport)
    assert all(candidate.request_id != request.id for candidate in cycle.candidates())


def test_earlier_stage_is_not_held_and_simulated_mode_does_not_hold(small_lab, engine):
    lab = small_lab
    request = lab.create()
    with engine.begin() as conn:
        conn.execute(
            update(t.stage_run).where(t.stage_run.c.request_id == request.id).values(status="cancelled")
        )
        conn.execute(
            update(t.request)
            .where(t.request.c.id == request.id)
            .values(status="running", cursor=0, base_sha="a" * 40, current_stage_id=None)
        )
        row = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
        steps = request_steps(conn, REGISTRY, row)
        final = REGISTRY.workflows[row.workflow].final.stages
        index = first_final(steps, len(final))
        assert schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC), follow_base=True)
        conn.execute(update(t.stage_run).where(t.stage_run.c.request_id == row.id).values(status="cancelled"))
        conn.execute(
            update(t.request)
            .where(t.request.c.id == row.id)
            .values(status="running", cursor=index, current_stage_id=None)
        )
        row = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
        schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC))
        row = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
        assert row.status != "running" or row.current_stage_id is not None


def test_broken_task_graph_does_not_break_candidates(small_lab, engine):
    lab = small_lab
    request = lab.run()
    with engine.begin() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
        final = REGISTRY.workflows[row.workflow].final.stages
        index = first_final(request_steps(conn, REGISTRY, row), len(final))
        conn.execute(update(t.stage_run).where(t.stage_run.c.request_id == row.id).values(status="cancelled"))
        conn.execute(
            update(t.request)
            .where(t.request.c.id == row.id)
            .values(status="running", cursor=index, base_sha="a" * 40, current_stage_id=None)
        )
        plan = conn.execute(select(t.plan).where(t.plan.c.request_id == row.id)).one()
        tasks = [dict(task, depends_on=[task["key"]]) for task in plan.payload["tasks"]]
        conn.execute(
            update(t.plan)
            .where(t.plan.c.request_id == row.id)
            .values(payload=plan.payload | {"tasks": tasks})
        )
    cycle = BaseCycle(engine, lab.settings, transport_for=lambda _: lab.transport)
    assert any(candidate.request_id == request.id for candidate in cycle.candidates())
