"""Chia task dưới khóa request; không gọi model hay đọc Git trong giao dịch."""

from uuid import uuid4

from sqlalchemy import insert, select, update

from aegisflow.api.decisions import change, request_steps
from aegisflow.contracts.artifacts import Plan
from aegisflow.contracts.entities import TaskStatus
from aegisflow.db import tables as t
from aegisflow.events import append_event
from aegisflow.manager.design_bundle import current_design
from aegisflow.manager.plan_approval import _replay, approved_plan, persist_refinement
from aegisflow.manager.refine import Refused, TaskState, TaskStates
from aegisflow.orchestration.attempts import unconfirmed_runtime
from aegisflow.orchestration.schedule import schedule_next

# Trần bảo thủ cho chia nhỏ; không lấy hạn mức từ model.
MAX_TASKS = 40


def snapshot(conn, case):
    accepted = approved_plan(conn, case.project_id, case.request_id)
    if accepted is None:
        return Refused(code="approval_required")
    plans = conn.execute(
        select(t.plan)
        .where(
            t.plan.c.project_id == case.project_id,
            t.plan.c.request_id == case.request_id,
        )
        .order_by(t.plan.c.version)
    ).all()
    design = (
        current_design(conn, case.project_id, case.request_id)
        if accepted.plan.payload.get("design_digest")
        else None
    )
    _, depths = _replay(plans, accepted.plan, design)
    tasks = conn.execute(
        select(t.task)
        .where(
            t.task.c.project_id == case.project_id,
            t.task.c.request_id == case.request_id,
        )
        .order_by(t.task.c.key)
    ).all()
    target = next((task for task in tasks if task.id == case.task_id), None)
    if target is None:
        return Refused(code="task_missing")
    return (
        Plan.model_validate(accepted.plan.payload),
        target.key,
        TaskStates(
            tasks=tuple(
                TaskState(key=task.key, status=TaskStatus(task.status), depth=depths.get(task.key, 0))
                for task in tasks
            ),
            max_tasks=MAX_TASKS,
        ),
    )


def apply(conn, case, request, at, registry, proposal):
    from aegisflow.manager.carry_out import _ask_owner

    if proposal is None or unconfirmed_runtime(conn, case.project_id, case.request_id):
        return _ask_owner(conn, case, request, at, registry)
    if (
        conn.scalar(
            select(t.attempt.c.id)
            .where(
                t.attempt.c.project_id == case.project_id,
                t.attempt.c.request_id == case.request_id,
                t.attempt.c.holds_write,
                t.attempt.c.ended_at.is_(None),
            )
            .limit(1)
        )
        is not None
    ):
        return _ask_owner(conn, case, request, at, registry)
    current = snapshot(conn, case)
    if isinstance(current, Refused):
        return _ask_owner(conn, case, request, at, registry)
    previous, task_key, history = current
    result = persist_refinement(
        conn, case.project_id, case.request_id, case.id, task_key, proposal.pieces, history
    )
    if isinstance(result, Refused):
        return _ask_owner(conn, case, request, at, registry)
    old = conn.execute(
        select(t.task).where(
            t.task.c.project_id == case.project_id,
            t.task.c.id == case.task_id,
        )
    ).one()
    change(conn, t.task, old, status="cancelled")
    estimate = sum(
        budget.max_tokens
        for name in registry.workflows[request.workflow].per_task
        if (budget := registry.stages[name].budget) is not None and budget.max_tokens is not None
    )
    old_keys = {task.key for task in previous.tasks}
    keys = tuple(task.key for task in result.tasks if task.key not in old_keys)
    for task in result.tasks:
        if task.key in old_keys:
            continue
        conn.execute(
            insert(t.task).values(
                project_id=case.project_id,
                request_id=case.request_id,
                id=uuid4().hex,
                key=task.key,
                title=task.title,
                status="planned",
                revision=1,
                token_estimate=estimate,
            )
        )
    # Công việc chưa nhận của bản cũ không được chạy với chỉ số bước mới.
    conn.execute(
        update(t.stage_run)
        .where(
            t.stage_run.c.project_id == case.project_id,
            t.stage_run.c.request_id == case.request_id,
            t.stage_run.c.status == "queued",
        )
        .values(status="cancelled", reason="split", revision=t.stage_run.c.revision + 1)
    )
    steps = request_steps(conn, registry, request)
    done = {state.key for state in history.tasks if state.status == TaskStatus.COMPLETED}
    cursor = next(
        i
        for i, step in enumerate(steps)
        if step.task_key is not None and step.task_key not in done and not step.skipped
    )
    change(
        conn,
        t.request,
        request,
        status="running",
        blocked_reason=None,
        previous_status=None,
        cursor=cursor,
        current_stage_id=None,
        updated_at=at,
    )
    request = conn.execute(
        select(t.request).where(
            t.request.c.project_id == case.project_id,
            t.request.c.id == case.request_id,
        )
    ).one()
    runs = schedule_next(conn, request, registry=registry, now=at)
    if not runs:
        raise ValueError("split_schedule_missing")
    first = conn.execute(
        select(t.stage_run).where(
            t.stage_run.c.project_id == case.project_id,
            t.stage_run.c.id == runs[0],
        )
    ).one()
    first_key = conn.scalar(
        select(t.task.c.key).where(
            t.task.c.project_id == case.project_id,
            t.task.c.id == first.task_id,
        )
    )
    conn.execute(
        update(t.manager_case)
        .where(
            t.manager_case.c.project_id == case.project_id,
            t.manager_case.c.id == case.id,
        )
        .values(repair_run_id=first.id if first_key == keys[0] else None, outcome="resolved")
    )
    append_event(
        conn,
        case.project_id,
        "manager.task_split",
        {
            "requestId": case.request_id,
            "taskKey": task_key,
            "reason": "split",
            "pieceCount": len(keys),
            "planVersion": result.version,
        },
        actor_id=None,
    )
