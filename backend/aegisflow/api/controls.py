"""Tạm dừng, chạy tiếp, hủy request và thử lại task. Luật giống reducer.ts của web."""

from datetime import datetime, timedelta
from functools import partial
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from sqlalchemy import Connection, Row, exists, func, select, update
from starlette.responses import Response

from aegisflow.api.commands import (
    Blocked,
    CommandContext,
    Outcome,
    Recorded,
    check_version,
    command_context,
    run_command,
)
from aegisflow.api.decisions import change, lock_row, missing, record, request_steps, step_values
from aegisflow.api.errors import ApiError
from aegisflow.api.project_lock import lock_project
from aegisflow.api.requests import repository_reason
from aegisflow.api.security import require_project
from aegisflow.api.transitions import next_request_status
from aegisflow.context import agent_pins
from aegisflow.contracts.base import Contract, Revision
from aegisflow.contracts.entities import GateKind, RequestStatus, StageRunStatus, TaskStatus
from aegisflow.db.tables import (
    approval,
    attempt,
    gate,
    plan,
    request,
    reservation,
    retry_grant,
    stage_run,
    task,
)
from aegisflow.delivery.carried_base import carried_bases
from aegisflow.delivery.merge_state import open_close, open_merge
from aegisflow.manager.cases import close_open
from aegisflow.manager.plan_approval import approved_plan
from aegisflow.orchestration.attempts import Grant, authorize_extra_attempt
from aegisflow.orchestration.dependencies import waiting_on, wake_dependents
from aegisflow.orchestration.registry import Registry, Step
from aegisflow.orchestration.repair import repair_target

_RETRY_LIMITS = {"temporary": 1, "scope": 1, "fix": 2}
_UNFINISHED_RUNS = (StageRunStatus.RUNNING, StageRunStatus.QUEUED, StageRunStatus.WAITING_APPROVAL)
_EVENTS = {"pause": "request.paused", "resume": "request.resumed", "cancel": "request.cancelled"}
_TOPICS = {"pause": "request.paused", "resume": "request.advance", "cancel": "request.cancelled"}

type Action = Literal["pause", "resume", "cancel"]


class VersionBody(Contract):
    revision: Revision


def _attempts(conn: Connection, project_id: str, request_id: str):
    """Attempt của request, kèm task_id của stage run."""
    return conn.execute(
        select(attempt, stage_run.c.task_id)
        .join(
            stage_run,
            (stage_run.c.project_id == attempt.c.project_id) & (stage_run.c.id == attempt.c.stage_run_id),
        )
        .where(attempt.c.project_id == project_id, stage_run.c.request_id == request_id)
        .order_by(attempt.c.id)
        .with_for_update(of=attempt)
    ).all()


def _cancel_remaining(
    conn: Connection,
    current: Row,
    now: datetime,
    *,
    cancel_tasks: bool = True,
    closed_reason: str = "request_cancelled",
) -> None:
    """Đóng mọi thứ còn mở. Usage và approval giữ lại, approval hết hiệu lực."""
    project_id, request_id = current.project_id, current.id
    deactivated = (
        (
            conn.execute(
                update(approval)
                .where(
                    approval.c.project_id == project_id,
                    approval.c.request_id == request_id,
                    approval.c.active,
                )
                .values(active=False)
                .returning(approval.c.gate_run_id)
            )
            .scalars()
            .all()
        )
        if cancel_tasks
        else []
    )
    decided = select(approval.c.gate_run_id).where(
        approval.c.project_id == project_id, approval.c.request_id == request_id
    )
    # Thứ tự khóa: task → stage_run/gate → attempt.
    tasks = conn.execute(
        select(task)
        .where(task.c.project_id == project_id, task.c.request_id == request_id)
        .order_by(task.c.id)
        .with_for_update()
    ).all()
    runs = conn.execute(
        select(stage_run)
        .where(
            stage_run.c.project_id == project_id,
            stage_run.c.request_id == request_id,
            stage_run.c.status.in_(_UNFINISHED_RUNS),
        )
        .order_by(stage_run.c.id)
        .with_for_update()
    ).all()
    conn.execute(
        update(gate)
        .where(
            gate.c.project_id == project_id,
            gate.c.request_id == request_id,
            gate.c.closed_at.is_(None),
            gate.c.gate_run_id.not_in(decided),
        )
        .values(
            revision=gate.c.revision + 1,
            closed_at=now,
            closed_reason=closed_reason if cancel_tasks else "superseded",
        )
    )
    conn.execute(
        update(gate)
        .where(gate.c.project_id == project_id, gate.c.gate_run_id.in_(deactivated))
        .values(revision=gate.c.revision + 1)
    )
    for run in runs:
        change(conn, stage_run, run, status=StageRunStatus.CANCELLED)

    attempts = _attempts(conn, project_id, request_id)
    ledger_attempts = set(
        conn.scalars(
            select(reservation.c.attempt_id).where(
                reservation.c.project_id == project_id,
                reservation.c.attempt_id.in_([a.id for a in attempts]),
            )
        )
    )
    ended = set()
    for row in attempts:
        if row.ended_at is None:
            legacy = {}
            if row.id not in ledger_attempts:
                ended.add(row.task_id)
                legacy = dict(pending_tokens=row.reserved_tokens, reserved_tokens=None)
            change(
                conn,
                attempt,
                row,
                ended_at=now,
                outcome="cancelled",
                holds_write=False,
                **legacy,
            )
    attempts = _attempts(conn, project_id, request_id)
    for row in tasks:
        values: dict[str, object] = {}
        if cancel_tasks and row.status != TaskStatus.COMPLETED:
            values["status"] = TaskStatus.CANCELLED
        if row.id in ended:  # như syncTaskBudgets của fixture
            own = [a for a in attempts if a.task_id == row.id]
            for column in ("reserved_tokens", "pending_tokens"):
                held = [a._mapping[column] for a in own if a._mapping[column] is not None]
                values[column] = sum(held) if held else None
            values["reconciled"] = values["pending_tokens"] is None
        if values:
            change(conn, task, row, **values)

    if cancel_tasks:
        close_open(conn, project_id, request_id, "owner_cancel", now)


def _control(
    ctx: CommandContext,
    registry: Registry,
    action: Action,
    request_id: str,
    body: VersionBody,
    conn: Connection,
    *,
    agent_version: str | None = None,
    verify_pin: bool = False,
) -> Outcome:
    reason = None
    if action == "resume" and "\x00" not in request_id:
        draft = conn.scalar(
            select(request.c.draft).where(request.c.project_id == ctx.project_id, request.c.id == request_id)
        )
        if draft:
            reason = repository_reason(conn, ctx.project_id, draft=False)
    if action == "resume":
        lock_project(conn, ctx.project_id)
    current = lock_row(conn, request, ctx.project_id, id=request_id)
    if verify_pin:
        agent_pins.check_request_version(current, agent_version)
    merging = open_merge(conn, ctx.project_id)
    merge_in_progress = merging is not None and merging.request_id == request_id
    if merge_in_progress:
        return Blocked(("merge_in_progress",))
    close_in_progress = open_close(conn, ctx.project_id, request_id) is not None
    if close_in_progress:
        return Blocked(("close_in_progress",))
    failed = check_version(request_id, current.revision, if_match=ctx.if_match, seen_revision=body.revision)
    if failed:
        return failed
    if action == "pause":
        return pause_request(ctx, current, conn, merging=merge_in_progress, closing=close_in_progress)
    now = ctx.sessions.clock()
    topic, values = _TOPICS[action], {}
    step = action
    if action == "resume" and current.draft:
        step, topic = "submit", "request.submitted"
        values["draft"] = False
    elif action == "resume":
        dependency_resume = (
            current.status == RequestStatus.BLOCKED and current.blocked_reason == "dependency_cancelled"
        )
        if current.status != RequestStatus.PAUSED and not dependency_resume:
            return Blocked(("not_applicable",))
        if dependency_resume and waiting_on(conn, current):
            return Blocked(("waiting_dependency",))
        destination = (
            (current.previous_status or "planning")
            if dependency_resume
            else ("blocked" if current.blocked_reason else current.previous_status)
        )
        if dependency_resume:
            values.update(blocked_reason=None, previous_status=None)
        step = f"resume_{destination}"
        if not current.blocked_reason:
            values["previous_status"] = None
        if destination in ("running", "pr_open"):
            steps = request_steps(conn, registry, current)
            if _unapproved_gate(conn, registry, current, steps, current.cursor) is not None:
                return Blocked(("approval_invalid",))
            payload = conn.scalar(
                select(plan.c.payload)
                .where(plan.c.project_id == current.project_id, plan.c.request_id == current.id)
                .order_by(plan.c.version.desc())
                .limit(1)
            )
            if (
                payload
                and payload.get("base_sha") != current.base_sha
                and payload.get("base_sha") not in carried_bases(conn, ctx.project_id, request_id)
            ):
                return Blocked(("base_changed",))
    else:
        values |= {"current_stage_id": None, "merge": None}
    try:
        status = next_request_status(RequestStatus(current.status), step)
    except ValueError:
        return Blocked(("not_applicable",))
    if step == "submit" and reason:
        return Blocked((reason,))
    if action == "cancel":
        _cancel_remaining(conn, current, now)
        values["policy_epoch"] = current.policy_epoch + 1
    change(conn, request, current, status=status, updated_at=now, **values)
    if action == "cancel":
        wake_dependents(conn, ctx.project_id, request_id, "cancelled")
    revision = current.revision + 1
    record(
        conn,
        ctx.project_id,
        ctx.actor,
        _EVENTS[action],
        topic,
        f"{request_id}:{revision}",
        {"request_id": request_id},
        now,
    )
    return Recorded({"requestId": request_id, "revision": revision})


def pause_request(
    ctx: CommandContext,
    current: Row,
    conn: Connection,
    *,
    merging: bool | None = None,
    closing: bool | None = None,
) -> Outcome:
    """Dừng một request đã khóa; Pause all dùng đúng luật này."""
    if merging is None:
        operation = open_merge(conn, ctx.project_id)
        merging = operation is not None and operation.request_id == current.id
    if merging:
        return Blocked(("merge_in_progress",))
    if closing is None:
        closing = open_close(conn, ctx.project_id, current.id) is not None
    if closing:
        return Blocked(("close_in_progress",))
    if current.draft:
        return Blocked(("not_applicable",))
    try:
        status = next_request_status(RequestStatus(current.status), "pause")
    except ValueError:
        return Blocked(("not_applicable",))
    now = ctx.sessions.clock()
    from aegisflow.db.tables import manager_case, manager_question
    from aegisflow.manager.question import close_questions

    blocked_reason = current.blocked_reason
    if blocked_reason == "manager_question":
        original = conn.scalar(
            select(manager_case.c.blocked_reason)
            .join(
                manager_question,
                (manager_question.c.project_id == manager_case.c.project_id)
                & (manager_question.c.case_id == manager_case.c.id),
            )
            .where(
                manager_question.c.project_id == current.project_id,
                manager_question.c.request_id == current.id,
                manager_question.c.closed_at.is_(None),
            )
        )
        if original is not None:
            blocked_reason = original
        queued = conn.execute(
            select(stage_run)
            .where(
                stage_run.c.project_id == current.project_id,
                stage_run.c.request_id == current.id,
                stage_run.c.reason == "manager_independent",
                stage_run.c.status == "queued",
            )
            .order_by(stage_run.c.id)
            .with_for_update()
        ).all()
        for run in queued:
            change(conn, stage_run, run, status=StageRunStatus.CANCELLED)
    close_questions(conn, current.project_id, current.id, "owner_pause", now)
    change(
        conn,
        request,
        current,
        status=status,
        blocked_reason=blocked_reason,
        updated_at=now,
        previous_status=current.previous_status or current.status,
    )
    revision = current.revision + 1
    record(
        conn,
        ctx.project_id,
        ctx.actor,
        _EVENTS["pause"],
        _TOPICS["pause"],
        f"{current.id}:{revision}",
        {"request_id": current.id},
        now,
    )
    return Recorded({"requestId": current.id, "revision": revision})


def _busy(conn: Connection, current: Row) -> bool:
    """Còn stage run chưa xong, hoặc còn cổng mở chưa quyết định."""
    running = select(stage_run.c.id).where(
        stage_run.c.project_id == current.project_id,
        stage_run.c.request_id == current.id,
        stage_run.c.status.in_(_UNFINISHED_RUNS),
    )
    undecided = select(gate.c.gate_run_id).where(
        gate.c.project_id == current.project_id,
        gate.c.request_id == current.id,
        gate.c.closed_at.is_(None),
        ~exists().where(
            approval.c.project_id == gate.c.project_id, approval.c.gate_run_id == gate.c.gate_run_id
        ),
    )
    return any(conn.execute(query.limit(1)).first() is not None for query in (running, undecided))


def _restart_index(conn: Connection, registry: Registry, current: Row, target: Row) -> int | None:
    """Bước chạy lại của task, tính từ lần hỏng mới nhất chưa được một lần thành công sau đó thay thế.

    retry_kind chọn đích theo route khai báo trong registry: fix → on_fail.route, scope →
    scope_error.route; temporary hoặc không khai báo route thì chính stage đã hỏng. Không có lần
    hỏng nào thì stage đầu của per_task. stage_run không ghi phiên bản plan nên chưa lọc theo plan.
    Không bao giờ vượt qua cổng chưa có quyết định duyệt còn hiệu lực. Khác fixture web, vốn
    luôn quay về per_task[0] và nhờ đó bỏ qua cả thiết kế lẫn cổng design của bugfix.
    """
    workflow = registry.workflows[current.workflow]
    steps = request_steps(conn, registry, current)

    def find(stage_id: str | None, task_key: str | None = target.key) -> int | None:
        matches = (i for i, s in enumerate(steps) if s.stage_id == stage_id and s.task_key == task_key)
        return next(matches, None)

    later = stage_run.alias()
    succeeded_since = exists().where(
        later.c.project_id == stage_run.c.project_id,
        later.c.task_id == stage_run.c.task_id,
        later.c.stage_id == stage_run.c.stage_id,
        later.c.status == StageRunStatus.SUCCEEDED,
        later.c.seq > stage_run.c.seq,
    )
    failed = conn.scalar(
        select(stage_run.c.stage_id)
        .where(
            stage_run.c.project_id == current.project_id,
            stage_run.c.task_id == target.id,
            stage_run.c.status == StageRunStatus.FAILED,
            ~succeeded_since,
        )
        .order_by(stage_run.c.seq.desc())
        .limit(1)
    )
    start = None
    if failed and (definition := registry.stages.get(failed)):
        route = {"fix": definition.on_fail, "scope": definition.scope_error}.get(target.retry_kind)
        start = find(route.route) if route else None
        if start is None:
            start = find(failed)
    if start is None:
        start = find(workflow.per_task[0])
    if start is None:
        return None
    latest = conn.execute(
        select(stage_run.c.stage_id)
        .where(stage_run.c.project_id == current.project_id, stage_run.c.task_id == target.id)
        .order_by(stage_run.c.seq.desc())
        .limit(1)
    ).first()
    if latest:
        latest_index = find(latest.stage_id)
        if latest_index is not None:
            start = min(start, latest_index)
    unapproved = _unapproved_gate(conn, registry, current, steps, start)
    if unapproved is not None:
        index, kind = unapproved
        return find(workflow.design.stages[0], None) if kind == GateKind.DESIGN else index
    return start


def _unapproved_gate(
    conn: Connection, registry: Registry, current: Row, steps: tuple[Step, ...], end: int
) -> tuple[int, GateKind] | None:
    """Cổng đầu tiên trước `end` chưa có duyệt còn hiệu lực."""
    workflow = registry.workflows[current.workflow]
    approved = set(
        conn.scalars(
            select(approval.c.gate).where(
                approval.c.project_id == current.project_id,
                approval.c.request_id == current.id,
                approval.c.decision == "approved",
                approval.c.active,
            )
        )
    )
    if approved_plan(conn, current.project_id, current.id) is None:
        approved.discard("plan")
    groups = ((GateKind.PLAN, workflow.planning), (GateKind.DESIGN, workflow.design.stages))
    for index, step in enumerate(steps[:end]):
        if step.skipped or registry.stages[step.stage_id].kind != "gate":
            continue
        kind = next((kind for kind, stages in groups if step.stage_id in stages), GateKind.PR)
        if kind not in approved:
            return index, kind
    return None


def _retry(
    ctx: CommandContext,
    registry: Registry,
    task_id: str,
    body: VersionBody,
    conn: Connection,
    *,
    agent_version: str | None = None,
) -> Outcome:
    if "\x00" in task_id:
        raise missing()
    request_id = conn.scalar(
        select(task.c.request_id).where(task.c.project_id == ctx.project_id, task.c.id == task_id)
    )
    if request_id is None:
        raise missing()
    current = lock_row(conn, request, ctx.project_id, id=request_id)
    agent_pins.check_request_version(current, agent_version)
    target = lock_row(conn, task, ctx.project_id, id=task_id)
    failed = check_version(task_id, target.revision, if_match=ctx.if_match, seen_revision=body.revision)
    if failed:
        return failed
    try:
        status = next_request_status(RequestStatus(current.status), "retry")
    except ValueError:
        return Blocked(("not_applicable",))
    if target.status not in (TaskStatus.FAILED, TaskStatus.BLOCKED) or _busy(conn, current):
        return Blocked(("not_applicable",))
    if (
        not target.reconciled
        or target.pending_tokens is not None
        or any(a.pending_tokens is not None for a in _attempts(conn, ctx.project_id, request_id))
    ):
        return Blocked(("reconciliation_required",))
    counts = conn.execute(
        select(task.c.retry_temporary + task.c.retry_fix + task.c.retry_scope).where(
            task.c.project_id == ctx.project_id, task.c.request_id == request_id
        )
    ).scalars()
    used = target._mapping[f"retry_{target.retry_kind}"]
    if (
        used >= _RETRY_LIMITS[target.retry_kind]
        or sum(counts) >= registry.workflows[current.workflow].max_extra_attempts_per_request
    ):
        return Blocked(("retry_limit",))
    if target.reserved_tokens is not None:
        return Blocked(("budget_exhausted",))

    start = _restart_index(conn, registry, current, target)
    if start is None:  # task không còn trong bản plan mới nhất
        return Blocked(("not_applicable",))
    steps = request_steps(conn, registry, current)
    now = ctx.sessions.clock()
    authorize_extra_attempt(
        conn,
        current,
        f"task:{task_id}:{current.revision}",
        "owner",
        registry=registry,
        task_id=task_id,
        now=now,
    )
    close_open(conn, ctx.project_id, request_id, "owner_retry", now)
    change(conn, task, target, status=TaskStatus.QUEUED, **{f"retry_{target.retry_kind}": used + 1})
    change(
        conn,
        request,
        current,
        status=status,
        updated_at=now,
        blocked_reason=None,
        previous_status=None,
        **step_values(steps, start),
    )
    revision = conn.scalar(
        select(request.c.revision).where(request.c.project_id == ctx.project_id, request.c.id == request_id)
    )
    assert revision is not None
    record(
        conn,
        ctx.project_id,
        ctx.actor,
        "retry",
        "request.advance",
        f"{request_id}:{revision}",
        {"request_id": request_id, "task_id": task_id},
        now,
    )
    return Recorded({"requestId": request_id, "revision": revision})


router = APIRouter()


def _prepare_control(http: Request, ctx: CommandContext, request_id: str, fallback: bool = False):
    with http.app.state.engine.connect() as conn:
        require_project(ctx.actor, ctx.project_id, conn)
    try:
        prepared = agent_pins.for_request(http.app.state.engine, ctx.project_id, request_id)
        return (prepared.registry, prepared.version) if prepared else (http.app.state.registry, None)
    except ApiError as error:
        if not fallback or error.status != 409:
            raise
        with http.app.state.engine.connect() as conn:
            version = conn.scalar(
                select(request.c.agent_version).where(
                    request.c.project_id == ctx.project_id, request.c.id == request_id
                )
            )
        return http.app.state.registry, version


def _run_control(
    ctx: CommandContext, http: Request, action: Action, request_id: str, body: VersionBody
) -> Response:
    registry, version = _prepare_control(http, ctx, request_id, action in ("pause", "cancel"))
    handler = partial(
        _control, ctx, registry, action, request_id, body, agent_version=version, verify_pin=True
    )
    return run_command(ctx, "control", f"requests/{request_id}/{action}", body, handler)


@router.post("/api/v1/projects/{project_id}/requests/{request_id}/pause")
def pause(
    request_id: str,
    body: VersionBody,
    http: Request,
    ctx: Annotated[CommandContext, Depends(command_context)],
) -> Response:
    return _run_control(ctx, http, "pause", request_id, body)


@router.post("/api/v1/projects/{project_id}/requests/{request_id}/resume")
def resume(
    request_id: str,
    body: VersionBody,
    http: Request,
    ctx: Annotated[CommandContext, Depends(command_context)],
) -> Response:
    return _run_control(ctx, http, "resume", request_id, body)


@router.post("/api/v1/projects/{project_id}/requests/{request_id}/cancel")
def cancel(
    request_id: str,
    body: VersionBody,
    http: Request,
    ctx: Annotated[CommandContext, Depends(command_context)],
) -> Response:
    return _run_control(ctx, http, "cancel", request_id, body)


@router.post("/api/v1/projects/{project_id}/tasks/{task_id}/retry")
def retry(
    task_id: str,
    body: VersionBody,
    http: Request,
    ctx: Annotated[CommandContext, Depends(command_context)],
) -> Response:
    with http.app.state.engine.connect() as conn:
        request_id = (
            conn.scalar(
                select(task.c.request_id).where(task.c.project_id == ctx.project_id, task.c.id == task_id)
            )
            if "\x00" not in task_id
            else None
        )
    if request_id is None:
        raise missing()
    registry, version = _prepare_control(http, ctx, request_id)
    handler = partial(_retry, ctx, registry, task_id, body, agent_version=version)
    return run_command(ctx, "retry", f"tasks/{task_id}/retry", body, handler)


def _retry_request(
    ctx: CommandContext,
    registry: Registry,
    request_id: str,
    body: VersionBody,
    conn: Connection,
    *,
    agent_version: str | None = None,
) -> Outcome:
    current = lock_row(conn, request, ctx.project_id, id=request_id)
    agent_pins.check_request_version(current, agent_version)
    failure = check_version(request_id, current.revision, if_match=ctx.if_match, seen_revision=body.revision)
    if failure:
        return failure
    if current.status not in (RequestStatus.FAILED, RequestStatus.BLOCKED):
        return Blocked(("not_applicable",))
    if current.blocked_reason == "reconciliation_required" or any(
        row.pending_tokens is not None for row in _attempts(conn, ctx.project_id, request_id)
    ):
        return Blocked(("reconciliation_required",))
    failed_task = conn.execute(
        select(task.c.id)
        .where(
            task.c.project_id == ctx.project_id,
            task.c.request_id == request_id,
            task.c.status == TaskStatus.FAILED,
        )
        .limit(1)
    ).first()
    if failed_task or _busy(conn, current):
        return Blocked(("not_applicable",))
    steps = request_steps(conn, registry, current)
    planning = (
        current.cursor < len(steps)
        and steps[current.cursor].stage_id in registry.workflows[current.workflow].planning
    )
    status = next_request_status(RequestStatus(current.status), "retry_planning" if planning else "retry")
    now = ctx.sessions.clock()
    repair = (
        None
        if planning or current.blocked_reason in ("budget", "budget_time")
        else repair_target(conn, current, registry)
    )
    if repair:
        previous_at = conn.scalar(
            select(func.max(retry_grant.c.at)).where(
                retry_grant.c.project_id == current.project_id,
                retry_grant.c.request_id == current.id,
            )
        )
        now = max(
            value for value in (now, repair[0].queued_at, previous_at) if value is not None
        ) + timedelta(microseconds=1)
    grant = None
    if current.blocked_reason not in ("budget", "budget_time"):
        grant = authorize_extra_attempt(
            conn,
            current,
            repair[0].id if repair else f"request:{request_id}:{current.revision}",
            "owner",
            registry=registry,
            now=now,
            event_key=f"owner_retry:{request_id}:{current.revision}",
            task_id=repair[3] if repair else None,
        )
    close_open(conn, ctx.project_id, request_id, "owner_retry", now)
    values = dict(status=status, previous_status=None, blocked_reason=None, updated_at=now)
    if repair and isinstance(grant, Grant):
        from aegisflow.orchestration.commit import route_failure

        route_failure(
            conn,
            current,
            repair[1],
            repair[2],
            grant,
            registry,
            now,
            follow_base=False,
            request_values=values,
        )
    else:
        change(conn, request, current, **values)
    revision = conn.scalar(
        select(request.c.revision).where(request.c.project_id == ctx.project_id, request.c.id == request_id)
    )
    assert revision is not None
    record(
        conn,
        ctx.project_id,
        ctx.actor,
        "retry",
        "request.advance",
        f"{request_id}:{revision}",
        {"request_id": request_id},
        now,
    )
    return Recorded({"requestId": request_id, "revision": revision})


@router.post("/api/v1/projects/{project_id}/requests/{request_id}/retry")
def retry_request(
    request_id: str,
    body: VersionBody,
    http: Request,
    ctx: Annotated[CommandContext, Depends(command_context)],
) -> Response:
    registry, version = _prepare_control(http, ctx, request_id)
    handler = partial(_retry_request, ctx, registry, request_id, body, agent_version=version)
    return run_command(ctx, "retry", f"requests/{request_id}/retry", body, handler)
