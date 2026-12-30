from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier
from uuid import uuid4

from sqlalchemy import func, select, update

from aegisflow.api.decisions import request_steps
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.orchestration.schedule import first_final, schedule_next
from tests.delivery.test_base_follow import cycle, decide, events, gate, push
from tests.orchestration.conftest import REGISTRY, run_jobs
from tests.orchestration.test_routed_adapter import HANDOFF
from tests.workflows.test_to_merge import merge, setup_lab, verify, watch


def held_lab(small_lab, app, monkeypatch, changed):
    import tests.delivery.small_lab as small_lab_module

    lab = setup_lab(small_lab, app)
    monkeypatch.setattr(
        small_lab_module,
        "run_jobs",
        lambda engine, store, adapter, **options: run_jobs(
            engine, store, adapter, follow_base=True, **options
        ),
    )
    moved = []

    def handoff(data, work):
        path = work / ("src/list-notes.mjs" if data.task_key == "TASK-001" else "test/list-notes.test.mjs")
        path.write_text(path.read_text().replace("25", "50"))
        if data.task_key == "TASK-002" and not moved:
            content = (lab.repo / changed).read_text() + "\n" if changed.startswith("src/") else "unrelated\n"
            moved.append(push(lab, changed, content))
            with lab.engine.begin() as conn:
                conn.execute(
                    update(t.repository_binding)
                    .where(t.repository_binding.c.id == lab.repository)
                    .values(remote_sha=moved[0])
                )
        return HANDOFF

    lab.script["handoff"] = handoff
    request = lab.run()
    assert len(moved) == 1
    with lab.engine.connect() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
        steps = request_steps(conn, REGISTRY, row)
        final = REGISTRY.workflows[row.workflow].final.stages
        index = first_final(steps, len(final))
        active = conn.scalar(
            select(func.count())
            .select_from(t.stage_run)
            .where(t.stage_run.c.request_id == request.id, t.stage_run.c.status.in_(("queued", "running")))
        )
        plan = conn.execute(
            select(t.approval).where(
                t.approval.c.request_id == request.id, t.approval.c.gate == "plan", t.approval.c.active
            )
        ).one()
    assert (row.status, row.cursor, row.current_stage_id, active) == ("running", index, None, 0)
    assert row.base_sha != moved[0]
    return lab, request, moved[0], plan, index, final[0]


def finish_merge(lab, request, new):
    lab.github.intent.base_sha = new
    request = lab.resume(request)
    assert request.status == "pr_open" and request.base_sha == new
    assert watch(lab)()
    assert decide(lab, request, gate(lab, request, "pr")).status_code == 200
    assert merge(lab)()
    verify(lab, request)
    assert lab.github.merges == [1] and lab.github.creates == 1
    assert lab.git(lab.remote, "rev-parse", "main^") == new


def test_held_then_carried_to_a_merge(small_lab, app, monkeypatch):
    lab, request, new, plan, _, _ = held_lab(small_lab, app, monkeypatch, "unrelated.txt")
    assert cycle(lab, [100])()
    with lab.engine.connect() as conn:
        assert conn.scalar(select(t.approval.c.active).where(t.approval.c.id == plan.id))
        assert conn.scalar(select(func.count()).select_from(t.approval_carryover)) == 1
    finish_merge(lab, request, new)
    assert [kind for kind, _ in lab.checks if kind != "task"] == ["request", "security"]


def test_held_then_replanned_to_a_merge(small_lab, app, monkeypatch):
    lab, request, new, plan, _, _ = held_lab(small_lab, app, monkeypatch, "src/list-notes.mjs")
    before = len([kind for kind, _ in lab.checks if kind == "task"])
    assert cycle(lab, [100])()
    run_jobs(lab.engine, lab.store, lab.adapter, follow_base=True)
    new_gate = gate(lab, request, "plan")
    assert new_gate.gate_run_id != plan.gate_run_id
    assert decide(lab, request, new_gate).status_code == 200
    finish_merge(lab, request, new)
    assert len([kind for kind, _ in lab.checks if kind == "task"]) > before


def test_cancel_while_held(small_lab, app, monkeypatch):
    lab, request, _, _, index, _ = held_lab(small_lab, app, monkeypatch, "unrelated.txt")
    with lab.engine.connect() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
    response = lab.client.post(
        f"/api/v1/projects/{lab.project}/requests/{request.id}/cancel",
        json={"revision": row.revision},
        headers=lab.signed_in | {"Idempotency-Key": uuid4().hex, "If-Match": etag_of(row.id, row.revision)},
    )
    assert response.status_code == 200
    assert not cycle(lab, [100])()
    with lab.engine.connect() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
        finals = conn.scalar(
            select(func.count())
            .select_from(t.stage_run)
            .where(t.stage_run.c.request_id == request.id, t.stage_run.c.step_index >= index)
        )
    assert row.status == "cancelled" and finals == 0
    assert not lab.pushes and not lab.github.pulls and not events(lab, request)


def test_two_workers_open_one_final_run(small_lab, app, monkeypatch):
    lab, request, _, _, index, stage = held_lab(small_lab, app, monkeypatch, "unrelated.txt")
    barrier = Barrier(2, timeout=30)
    follow = cycle(lab, [100])

    def work(kind):
        barrier.wait()
        if kind == "base":
            return follow()
        with lab.engine.begin() as conn:
            row = conn.execute(select(t.request).where(t.request.c.id == request.id).with_for_update()).one()
            return schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC), follow_base=True)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(work, kind) for kind in ("base", "schedule")]
        for future in futures:
            future.result(timeout=30)
    with lab.engine.connect() as conn:
        runs = conn.execute(
            select(t.stage_run).where(
                t.stage_run.c.request_id == request.id,
                t.stage_run.c.step_index == index,
                t.stage_run.c.stage_id == stage,
            )
        ).all()
    assert len(runs) == 1 and runs[0].status == "queued"
    assert len(events(lab, request)) == 1
