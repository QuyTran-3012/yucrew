"""Trả lời một lần dưới khóa request; không thay đổi quỹ hay quyền."""

import json
from functools import partial
from typing import Annotated, Self

from fastapi import APIRouter, Depends, Request
from pydantic import Field, model_validator
from sqlalchemy import select, update
from starlette.responses import JSONResponse, Response

from aegisflow.api.commands import (
    Blocked,
    CommandContext,
    Recorded,
    Stale,
    check_version,
    command_context,
    run_command,
)
from aegisflow.api.decisions import change, lock_row, request_steps, supersede_gates, valid_text
from aegisflow.api.errors import ApiError
from aegisflow.api.security import require_project
from aegisflow.contracts.base import Contract, Id, Revision
from aegisflow.contracts.entities import GateKind
from aegisflow.db import tables as t
from aegisflow.events import append_event
from aegisflow.execution.adapter import OwnerFeedback
from aegisflow.manager.carry_out import lock_work
from aegisflow.manager.plan_approval import approved_plan
from aegisflow.manager.question import binding_matches, close_questions, plain
from aegisflow.manager.settings import read
from aegisflow.orchestration.attempts import Grant, authorize_extra_attempt, unconfirmed_runtime
from aegisflow.orchestration.repair import repair_target


class ManagerAnswer(Contract):
    questionId: Id
    revision: Revision
    optionId: Id | None
    text: Annotated[str, Field(strict=True, min_length=1, max_length=1000)] | None

    @model_validator(mode="after")
    def one_answer(self) -> Self:
        if (self.optionId is None) == (self.text is None):
            raise ValueError("exactly_one_answer")
        if self.text is not None and (not self.text.strip() or not valid_text(self.text)):
            raise ValueError("invalid_text")
        return self


class ManagerAnswerResult(Contract):
    revision: Revision


def _failed_before_plan(run, steps, registry) -> bool:
    plan_index = next(
        i
        for i, step in enumerate(steps)
        if any(output.name == "plan" for output in registry.stages[step.stage_id].outputs)
    )
    return run.step_index < plan_index


def answer(conn, ctx, request_id, body, registry):
    require_project(ctx.actor, ctx.project_id, conn)
    if ctx.actor.kind != "owner":
        raise ApiError(403, "owner_required", "Only the owner can do this")
    current = lock_row(conn, t.request, ctx.project_id, id=request_id)
    lock_work(conn, current)
    q = conn.execute(
        select(t.manager_question)
        .where(
            t.manager_question.c.project_id == ctx.project_id,
            t.manager_question.c.request_id == request_id,
            t.manager_question.c.id == body.questionId,
        )
        .with_for_update()
    ).first()
    if q is None:
        raise ApiError(404, "not_found", "Not found")
    failed = check_version(q.id, q.revision, if_match=ctx.if_match, seen_revision=body.revision)
    if failed:
        return failed
    if q.closed_at is not None or current.status != "blocked" or current.blocked_reason != "manager_question":
        return Stale(q.revision)
    option = next((o for o in q.payload["options"] if o["id"] == body.optionId), None)
    if body.optionId is not None and option is None:
        return Blocked(("invalid_option",))
    cancel = body.optionId == "cancel"
    if not cancel and (
        unconfirmed_runtime(conn, ctx.project_id, request_id)
        or conn.scalar(
            select(t.attempt.c.id)
            .where(
                t.attempt.c.project_id == ctx.project_id,
                t.attempt.c.request_id == request_id,
                t.attempt.c.pending_tokens.is_not(None),
            )
            .limit(1)
        )
    ):
        return Blocked(("reconciliation_required",))
    if not cancel and conn.scalar(
        select(t.attempt.c.id)
        .where(
            t.attempt.c.project_id == ctx.project_id,
            t.attempt.c.request_id == request_id,
            t.attempt.c.ended_at.is_(None),
        )
        .limit(1)
    ):
        return Blocked(("reconciliation_required",))
    from aegisflow.api.controls import _cancel_remaining
    from aegisflow.orchestration.commit import route_failure

    case = conn.execute(
        select(t.manager_case).where(
            t.manager_case.c.project_id == ctx.project_id, t.manager_case.c.id == q.case_id
        )
    ).one()
    run = conn.execute(
        select(t.stage_run).where(
            t.stage_run.c.project_id == ctx.project_id, t.stage_run.c.id == case.stage_run_id
        )
    ).one()
    if not binding_matches(conn, q, case=case, run=run):
        return Stale(q.revision)
    steps = request_steps(conn, registry, current)
    replan = bool(option and option["needsApproval"])
    retry_before_plan = not replan and _failed_before_plan(run, steps, registry)
    planning = replan or (
        run.stage_id in registry.workflows[current.workflow].planning and not retry_before_plan
    )
    target, task_id = run.step_index, case.task_id
    if planning:
        target = next(
            i
            for i, step in enumerate(steps)
            if any(o.name == "plan" for o in registry.stages[step.stage_id].outputs)
        )
        task_id = None
    elif not retry_before_plan:
        repair = repair_target(conn, current, registry, manager=True)
        if repair:
            steps, target, task_id = repair[1:]
    if not planning and not cancel and not retry_before_plan:
        plan = conn.execute(
            select(t.plan)
            .where(t.plan.c.project_id == ctx.project_id, t.plan.c.request_id == request_id)
            .order_by(t.plan.c.version.desc())
            .limit(1)
        ).first()
        if (
            plan is None
            or plan.version != run.plan_version
            or not approved_plan(conn, ctx.project_id, request_id, version=plan.version)
        ):
            return Blocked(("approval_required",))
    at = ctx.sessions.clock()
    if body.text is not None:
        note = plain(body.text)
    else:
        assert option is not None
        note = plain(option["label"] + ": " + option["effect"])
    tries = read(conn).perTask
    # Đóng trước khi route để các lệnh thay thế không đóng câu trả lời lần nữa.
    close_questions(conn, ctx.project_id, request_id, "answered", at)
    runs = ()
    if cancel:
        _cancel_remaining(conn, current, at)
        change(conn, t.request, current, status="cancelled", blocked_reason=None, updated_at=at)
    else:
        _cancel_remaining(conn, current, at, cancel_tasks=False)
        grant = authorize_extra_attempt(
            conn,
            current,
            run.id,
            "owner",
            registry=registry,
            task_id=task_id,
            now=at,
            event_key=f"manager_answer:{q.id}",
        )
        if not isinstance(grant, Grant):
            raise ValueError("owner_grant_refused")
        if planning:
            supersede_gates(conn, current, (GateKind.PLAN, GateKind.DESIGN, GateKind.PR), None, at)
            conn.execute(
                update(t.approval)
                .where(
                    t.approval.c.project_id == ctx.project_id,
                    t.approval.c.request_id == request_id,
                    t.approval.c.active,
                )
                .values(active=False)
            )
        runs = route_failure(
            conn,
            current,
            steps,
            target,
            grant,
            registry,
            at,
            follow_base=False,
            request_values=dict(
                status="planning" if planning else "running",
                blocked_reason=None,
                previous_status=None,
                updated_at=at,
            ),
        )
        if not runs:
            raise ValueError("owner_restart_missing")
    answered_task = q.task_id if planning or cancel else task_id
    conn.execute(
        update(t.manager_question)
        .where(t.manager_question.c.project_id == ctx.project_id, t.manager_question.c.id == q.id)
        .values(
            answered_at=at,
            task_id=answered_task,
            option_id=body.optionId,
            answer_text=plain(body.text) if body.text is not None else None,
            feedback=note,
            feedback_run_id=runs[0] if runs else None,
            remaining_tries=tries,
        )
    )
    append_event(
        conn,
        ctx.project_id,
        "manager.answered",
        {
            "requestId": request_id,
            "code": "cancel" if cancel else "replan" if planning else "retry",
            "perTask": tries,
            "taskKey": conn.scalar(
                select(t.task.c.key).where(
                    t.task.c.project_id == ctx.project_id, t.task.c.id == answered_task
                )
            )
            if answered_task
            else None,
        },
        actor_id=ctx.actor.id,
    )
    revision = conn.scalar(
        select(t.request.c.revision).where(
            t.request.c.project_id == ctx.project_id, t.request.c.id == request_id
        )
    )
    return Recorded({"revision": revision})


def feedback(conn, request, run):
    row = conn.execute(
        select(t.manager_question)
        .where(
            t.manager_question.c.project_id == request.project_id,
            t.manager_question.c.request_id == request.id,
            t.manager_question.c.answered_at.is_not(None),
            t.manager_question.c.feedback_run_id == run.id,
        )
        .order_by(t.manager_question.c.answered_at.desc())
        .limit(1)
    ).first()
    return OwnerFeedback(gate="manager", comment=row.feedback, decision_id=row.id) if row else None


router = APIRouter()


@router.post(
    "/api/v1/projects/{project_id}/requests/{request_id}/manager/answer", response_model=ManagerAnswerResult
)
def answer_question(
    request_id: str,
    body: ManagerAnswer,
    http: Request,
    ctx: Annotated[CommandContext, Depends(command_context)],
) -> Response:
    from aegisflow.api.controls import _prepare_control

    registry, _ = _prepare_control(http, ctx, request_id)
    response = run_command(
        ctx,
        "manager_answer",
        f"requests/{request_id}/manager/answer",
        body,
        partial(answer, ctx=ctx, request_id=request_id, body=body, registry=registry),
    )
    if response.status_code in (200, 412):
        payload = json.loads(bytes(response.body))
        if response.status_code == 200:
            payload = payload["value"]
        else:
            payload["code"] = "stale_revision"
        return JSONResponse(payload, status_code=response.status_code)
    return response
