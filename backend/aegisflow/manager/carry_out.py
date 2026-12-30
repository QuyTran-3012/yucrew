"""Thực hiện quyết định trong giao dịch giữ khóa request và công việc."""

from datetime import timedelta

from sqlalchemy import func, select, update

from aegisflow.api.decisions import request_steps
from aegisflow.db import tables as t
from aegisflow.manager.plan_approval import approved_plan
from aegisflow.orchestration.attempts import Grant, authorize_extra_attempt, unconfirmed_runtime
from aegisflow.orchestration.outputs import adapter_outputs
from aegisflow.orchestration.repair import repair_target
from aegisflow.orchestration.schedule import after_merge


def lock_work(conn, request):
    for table in (t.task, t.stage_run, t.attempt):
        conn.execute(
            select(table.c.id)
            .where(table.c.project_id == request.project_id, table.c.request_id == request.id)
            .order_by(table.c.id)
            .with_for_update()
        ).all()


def _ask_owner(conn, case, request, at, registry=None):
    from aegisflow.manager.question import open_question
    from aegisflow.manager.ticket import Ticket

    stored = conn.scalar(
        select(t.manager_case.c.ticket).where(
            t.manager_case.c.project_id == case.project_id, t.manager_case.c.id == case.id
        )
    )
    fallback = conn.scalar(
        select(t.manager_decision.c.cause).where(
            t.manager_decision.c.project_id == case.project_id,
            t.manager_decision.c.event_key == f"{case.id}:fallback",
        )
    )
    ticket = (
        Ticket.model_validate(stored)
        if not fallback and stored and stored.get("action") == "ask_owner"
        else None
    )
    open_question(
        conn,
        case,
        request,
        at,
        ticket=ticket,
        code=None if ticket else fallback or "manager_no_choice",
        registry=registry,
    )


def restart(conn, case, request, at, registry, steps, target, task_id):
    from aegisflow.orchestration.commit import route_failure

    if (
        request.status != "blocked"
        or request.blocked_reason != "manager_fixing"
        or after_merge(request)
        or unconfirmed_runtime(conn, case.project_id, case.request_id)
    ):
        return
    if (
        conn.scalar(
            select(t.manager_case.c.repair_run_id).where(
                t.manager_case.c.project_id == case.project_id,
                t.manager_case.c.id == case.id,
            )
        )
        is not None
    ):
        return
    planning = steps[target].stage_id in registry.workflows[request.workflow].planning
    plan = conn.execute(
        select(t.plan)
        .where(t.plan.c.project_id == case.project_id, t.plan.c.request_id == case.request_id)
        .order_by(t.plan.c.version.desc())
        .limit(1)
    ).first()
    failed = conn.execute(
        select(t.stage_run).where(
            t.stage_run.c.project_id == case.project_id,
            t.stage_run.c.request_id == case.request_id,
            t.stage_run.c.id == case.stage_run_id,
        )
    ).one()
    task_status = (
        conn.scalar(
            select(t.task.c.status).where(
                t.task.c.project_id == case.project_id,
                t.task.c.request_id == case.request_id,
                t.task.c.id == case.task_id,
            )
        )
        if case.task_id is not None
        else None
    )
    if failed.status != "failed" or (case.task_id is not None and task_status != "failed"):
        return _ask_owner(conn, case, request, at)
    approved = (
        plan is not None
        and plan.version == failed.plan_version
        and approved_plan(conn, case.project_id, case.request_id, version=plan.version) is not None
    )
    if not planning and not approved:
        return _ask_owner(conn, case, request, at)
    previous = conn.scalar(
        select(func.max(t.retry_grant.c.at)).where(
            t.retry_grant.c.project_id == case.project_id,
            t.retry_grant.c.request_id == case.request_id,
        )
    )
    at = max(value for value in (at, previous) if value is not None) + timedelta(microseconds=1)
    grant = authorize_extra_attempt(
        conn,
        request,
        case.stage_run_id,
        "manager",
        registry=registry,
        task_id=task_id,
        now=at,
        event_key=f"manager:{case.id}",
    )
    if not isinstance(grant, Grant):
        return _ask_owner(conn, case, request, at)
    runs = route_failure(
        conn,
        request,
        steps,
        target,
        grant,
        registry,
        at,
        follow_base=False,
        request_values=dict(
            status="running",
            blocked_reason=None,
            previous_status=None,
            updated_at=at,
        ),
    )
    if not runs:
        raise ValueError("manager_restart_missing")
    conn.execute(
        update(t.manager_case)
        .where(
            t.manager_case.c.project_id == case.project_id,
            t.manager_case.c.id == case.id,
        )
        .values(repair_run_id=runs[0], outcome="pending")
    )


def _retry_with_guidance(conn, case, request, at, registry):
    run = conn.execute(
        select(t.stage_run).where(
            t.stage_run.c.project_id == case.project_id,
            t.stage_run.c.id == case.stage_run_id,
            t.stage_run.c.request_id == case.request_id,
        )
    ).one()
    if run.status != "failed":
        return _ask_owner(conn, case, request, at)
    repair = repair_target(conn, request, registry, manager=True)
    steps, target, task_id = (
        repair[1:]
        if repair
        else (
            request_steps(conn, registry, request),
            run.step_index,
            run.task_id,
        )
    )
    return restart(conn, case, request, at, registry, steps, target, task_id)


def _back_to_task(conn, case, request, at, registry):
    ticket = conn.scalar(
        select(t.manager_case.c.ticket).where(
            t.manager_case.c.project_id == case.project_id, t.manager_case.c.id == case.id
        )
    )
    key = ticket.get("target_task") if ticket else None
    task = conn.execute(
        select(t.task).where(
            t.task.c.project_id == case.project_id,
            t.task.c.request_id == case.request_id,
            t.task.c.key == key,
        )
    ).first()
    if task is None or task.status != "completed":
        return _ask_owner(conn, case, request, at)
    steps = request_steps(conn, registry, request)
    target = next(
        (
            i
            for i, step in enumerate(steps)
            if step.task_key == key
            and not step.skipped
            and adapter_outputs(registry.stages[step.stage_id], request.workflow)
            == frozenset({"diff", "handoff"})
        ),
        None,
    )
    if target is None:
        return _ask_owner(conn, case, request, at)
    return restart(conn, case, request, at, registry, steps, target, task.id)


def _rerun_check(conn, case, request, at, registry):
    run = conn.execute(
        select(t.stage_run).where(
            t.stage_run.c.project_id == case.project_id,
            t.stage_run.c.request_id == case.request_id,
            t.stage_run.c.id == case.stage_run_id,
        )
    ).one()
    return restart(
        conn,
        case,
        request,
        at,
        registry,
        request_steps(conn, registry, request),
        run.step_index,
        run.task_id,
    )


def _split_tasks(conn, case, request, at, registry, *, proposal=None):
    from aegisflow.manager.split import apply

    return apply(conn, case, request, at, registry, proposal)


_HANDLERS = {
    "ask_owner": _ask_owner,
    "retry_with_guidance": _retry_with_guidance,
    "stronger_model": _retry_with_guidance,
    "other_cli": _retry_with_guidance,
    "back_to_task": _back_to_task,
    "rerun_check": _rerun_check,
    "prepare_environment": _rerun_check,
    "split_tasks": _split_tasks,
}


def carry_out(conn, case, decision, request, at, registry, *, proposal=None):
    if request.status != "blocked" or request.blocked_reason != "manager_fixing" or after_merge(request):
        return
    from aegisflow.manager.decide import Accepted, collect, decide
    from aegisflow.manager.question import open_question
    from aegisflow.manager.ticket import Ticket

    stored = conn.scalar(
        select(t.manager_case.c.ticket).where(
            t.manager_case.c.project_id == case.project_id, t.manager_case.c.id == case.id
        )
    )
    facts = collect(conn, case, request, registry, at, exclude_current=True)
    if not facts.settings.enabled:
        conn.execute(
            update(t.request)
            .where(t.request.c.project_id == case.project_id, t.request.c.id == case.request_id)
            .values(
                status=case.original_status,
                blocked_reason=case.blocked_reason,
                revision=request.revision + 1,
                updated_at=at,
            )
        )
        return
    if decision.action not in _HANDLERS or not stored or stored.get("action") != decision.action:
        return open_question(conn, case, request, at, code="action_not_allowed", registry=registry)
    permission = decide(Ticket.model_validate(stored), facts)
    if not isinstance(permission, Accepted):
        return open_question(conn, case, request, at, code=permission.code, registry=registry)
    if decision.action == "split_tasks":
        return _HANDLERS[decision.action](conn, case, request, at, registry, proposal=proposal)
    _HANDLERS[decision.action](conn, case, request, at, registry)
