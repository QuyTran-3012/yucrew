"""Số liệu giới hạn của project."""

from datetime import datetime, timedelta
from inspect import signature
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy import func, select

from aegisflow.api.security import require_actor, require_project
from aegisflow.api.sessions import Actor
from aegisflow.api.views import View
from aegisflow.db import tables as t
from aegisflow.orchestration.attempts import _LIMITS
from aegisflow.runtime.capacity import acquire_slot

router = APIRouter()


class CauseLimit(View):
    count: int
    scope: str


class Guardrails(View):
    fromAt: datetime
    toAt: datetime
    decisions: dict[str, int]
    decisionsMissingRule: int
    attempts: dict[str, int]
    extraGranted: int
    extraRefused: int
    gates: dict[str, int]
    blocked: dict[str, int]
    blockedMissingReason: int
    extraPerRequest: dict[str, int]
    extraPerCause: dict[str, CauseLimit]
    sandboxSlots: int


@router.get("/api/v1/projects/{project_id}/guardrails")
def guardrails(project_id: str, http: Request, actor: Annotated[Actor, Depends(require_actor)]) -> Guardrails:
    with http.app.state.engine.connect() as conn:
        require_project(actor, project_id, conn)
        now = conn.scalar(select(func.clock_timestamp()))
        start = now - timedelta(days=30)

        def counts(column, table, *conditions):
            return {
                str(key): count
                for key, count in conn.execute(
                    select(column, func.count())
                    .where(table.c.project_id == project_id, *conditions)
                    .group_by(column)
                )
                if key is not None
            }

        decisions = counts(
            t.manager_decision.c.rule,
            t.manager_decision,
            t.manager_decision.c.at >= start,
            t.manager_decision.c.at <= now,
            t.manager_decision.c.cause != "route",
        )
        attempts = counts(
            t.attempt.c.error_kind, t.attempt, t.attempt.c.started_at >= start, t.attempt.c.started_at <= now
        )
        extra = counts(
            t.manager_decision.c.action,
            t.manager_decision,
            t.manager_decision.c.code == "extra_attempt",
            t.manager_decision.c.at >= start,
            t.manager_decision.c.at <= now,
        )
        gates = counts(
            t.approval.c.decision,
            t.approval,
            t.approval.c.decided_at >= start,
            t.approval.c.decided_at <= now,
        )
        blocked = counts(t.request.c.blocked_reason, t.request, t.request.c.status == "blocked")
        missing_rule = conn.execute(
            select(func.count())
            .select_from(t.manager_decision)
            .where(
                t.manager_decision.c.project_id == project_id,
                t.manager_decision.c.rule.is_(None),
                t.manager_decision.c.cause != "route",
                t.manager_decision.c.at >= start,
                t.manager_decision.c.at <= now,
            )
        ).scalar_one()
        missing_reason = conn.execute(
            select(func.count())
            .select_from(t.request)
            .where(
                t.request.c.project_id == project_id,
                t.request.c.status == "blocked",
                t.request.c.blocked_reason.is_(None),
            )
        ).scalar_one()
    return Guardrails(
        fromAt=start,
        toAt=now,
        decisions=decisions,
        decisionsMissingRule=missing_rule,
        attempts=attempts,
        extraGranted=extra.get("granted", 0),
        extraRefused=sum(v for k, v in extra.items() if k != "granted"),
        gates=gates,
        blocked=blocked,
        blockedMissingReason=missing_reason,
        extraPerRequest={
            name: workflow.max_extra_attempts_per_request
            for name, workflow in http.app.state.registry.workflows.items()
        },
        extraPerCause={name: CauseLimit(count=value[0], scope=value[1]) for name, value in _LIMITS.items()},
        sandboxSlots=signature(acquire_slot).parameters["limit"].default,
    )
