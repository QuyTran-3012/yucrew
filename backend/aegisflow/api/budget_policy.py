"""Đọc lịch sử và đổi trần ngân sách ngày."""

from datetime import datetime
from typing import Annotated, Any, cast
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import Field
from sqlalchemy import String, and_, func, select
from sqlalchemy import cast as sql_cast

from aegisflow.api.commands import (
    CommandContext,
    Conflict,
    Recorded,
    Stale,
    check_version,
    command_context,
    run_command,
)
from aegisflow.api.decisions import missing
from aegisflow.api.paging import page
from aegisflow.api.security import require_actor, require_project, writer
from aegisflow.api.sessions import Actor
from aegisflow.api.views import View
from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.usage.policy import day_of
from aegisflow.usage.policy_rows import PolicyConflict, active_policy, change_limit, policy_lock

router = APIRouter()
_MAX_TOKENS = 2**53 - 1
_GLOBAL_ID = "budget-policy:global"


class PolicyBody(Contract):
    dayTokens: Annotated[int, Field(strict=True, ge=1, le=_MAX_TOKENS)]
    alertPercent: Annotated[int, Field(strict=True, ge=1, le=100)]
    reason: Annotated[str, Field(strict=True, min_length=1, max_length=500, pattern=r"\S")]
    revision: Annotated[int, Field(strict=True, ge=0)]


class PolicyHistory(View):
    revision: int
    dayTokens: int
    alertPercent: int
    reason: str
    actorName: str
    time: datetime


class PolicyView(View):
    dayTokens: int
    alertPercent: int
    dayTokensSource: str
    alertPercentSource: str
    revision: int
    spent: int
    held: int
    pending: int
    timezone: str
    history: tuple[PolicyHistory, ...]
    nextCursor: str | None


def _scope_id(project_id: str | None) -> str:
    return _GLOBAL_ID if project_id is None else f"budget-policy:project:{project_id}"


def _latest(conn, project_id: str | None):
    return conn.execute(
        select(t.budget_policy)
        .where(t.budget_policy.c.project_id.is_not_distinct_from(project_id))
        .order_by(t.budget_policy.c.revision.desc())
        .limit(1)
    ).first()


def _view(
    project_id: str | None, http: Request, actor: Actor, cursor: str | None, limit: int, response: Response
):
    if project_id is not None and "\x00" in project_id:
        raise missing()
    if actor.kind != "owner":
        raise missing()
    defaults = http.app.state.budget_policy
    with http.app.state.engine.connect() as conn:
        policy_lock(conn)
        if project_id is not None:
            require_project(actor, project_id, conn)
        row = _latest(conn, project_id)
        global_row = _latest(conn, None) if project_id is not None else row
        policy = active_policy(conn, defaults, project_id)
        today = day_of(policy, datetime.now(ZoneInfo(policy.timezone)))
        tokens = policy.global_day_tokens if project_id is None else policy.project_day_tokens
        funds = t.budget_fund
        fund = conn.execute(
            select(funds.c.spent_tokens, funds.c.held_tokens, funds.c.id).where(
                funds.c.scope == ("global_day" if project_id is None else "project_day"),
                funds.c.project_id.is_not_distinct_from(project_id),
                funds.c.period == today,
            )
        ).first()
        pending_query = (
            select(func.coalesce(func.sum(t.reservation_fund.c.held_tokens), 0))
            .join(
                t.reservation,
                and_(
                    t.reservation.c.project_id == t.reservation_fund.c.project_id,
                    t.reservation.c.id == t.reservation_fund.c.reservation_id,
                ),
            )
            .where(t.reservation.c.status == "pending")
        )
        if fund is None:
            pending = 0
        else:
            pending = conn.scalar(pending_query.where(t.reservation_fund.c.fund_id == fund.id)) or 0
        query = (
            select(
                t.budget_policy.c.revision,
                t.budget_policy.c.day_tokens,
                t.budget_policy.c.alert_percent,
                t.budget_policy.c.reason,
                t.actor.c.name.label("actor_name"),
                t.budget_policy.c.created_at,
                sql_cast(t.budget_policy.c.id, String).label("cursor_id"),
            )
            .join(t.actor, t.actor.c.id == t.budget_policy.c.actor_id)
            .where(t.budget_policy.c.project_id.is_not_distinct_from(project_id))
        )
        rows, next_cursor = page(
            conn,
            cast(Any, query),
            t.budget_policy.c.created_at,
            query.selected_columns.cursor_id,
            cursor=cursor,
            limit=limit,
            descending=True,
        )
        response.headers["ETag"] = etag_of(_scope_id(project_id), row.revision if row else 0)
        return PolicyView(
            dayTokens=tokens,
            alertPercent=policy.alert_percent,
            dayTokensSource="row" if row else "settings",
            alertPercentSource="row" if row or global_row else "settings",
            revision=row.revision if row else 0,
            spent=fund.spent_tokens if fund else 0,
            held=fund.held_tokens if fund else 0,
            pending=pending,
            timezone=policy.timezone,
            history=tuple(
                PolicyHistory(
                    revision=item.revision,
                    dayTokens=item.day_tokens,
                    alertPercent=item.alert_percent,
                    reason=item.reason,
                    actorName=item.actor_name,
                    time=item.created_at,
                )
                for item in rows
            ),
            nextCursor=next_cursor,
        )


@router.get("/api/v1/projects/{project_id}/budget-policy", response_model=PolicyView)
def project_policy(
    project_id: str,
    http: Request,
    response: Response,
    actor: Annotated[Actor, Depends(require_actor)],
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> PolicyView:
    return _view(project_id, http, actor, cursor, limit, response)


@router.get("/api/v1/budget-policy", response_model=PolicyView)
def global_policy(
    http: Request,
    response: Response,
    actor: Annotated[Actor, Depends(require_actor)],
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> PolicyView:
    return _view(None, http, actor, cursor, limit, response)


def _context(project_id: str | None, http: Request, actor: Actor) -> CommandContext:
    return CommandContext(
        engine=http.app.state.engine,
        sessions=http.app.state.sessions,
        token=http.state.token,
        actor=actor,
        project_id=project_id or "",
        idempotency_key=http.headers.get("idempotency-key", ""),
        if_match=http.headers.get("if-match"),
        trace_id=http.state.trace_id,
        global_scope=project_id is None,
    )


def _post(project_id: str | None, body: PolicyBody, http: Request, ctx: CommandContext) -> Response:
    object_id = _scope_id(project_id)

    def handle(conn):
        current = _latest(conn, project_id)
        revision = current.revision if current else 0
        if failure := check_version(object_id, body.revision, if_match=ctx.if_match, seen_revision=revision):
            return failure
        try:
            result = change_limit(
                conn,
                http.app.state.budget_policy,
                project_id=project_id,
                day_tokens=body.dayTokens,
                alert_percent=body.alertPercent,
                reason=body.reason,
                expected_revision=body.revision,
                actor_id=ctx.actor.id,
                command_key=ctx.idempotency_key if project_id is None else None,
            )
        except PolicyConflict:
            latest = _latest(conn, project_id)
            return Stale(latest.revision if latest else 0)
        return Recorded({"revision": result.revision})

    def replay(conn):
        saved = conn.execute(
            select(t.budget_policy).where(
                t.budget_policy.c.project_id.is_(None),
                t.budget_policy.c.actor_id == ctx.actor.id,
                t.budget_policy.c.command_key == ctx.idempotency_key,
            )
        ).first()
        if saved is None:
            return None
        before = saved.revision - 1
        same = (body.dayTokens, body.alertPercent, body.reason, body.revision, ctx.if_match) == (
            saved.day_tokens,
            saved.alert_percent,
            saved.reason,
            before,
            etag_of(object_id, before),
        )
        return Recorded({"revision": saved.revision}) if same else Conflict("idempotency_conflict")

    return run_command(
        ctx, "budget-policy", object_id, body, handle, replay=replay if project_id is None else None
    )


@router.post("/api/v1/projects/{project_id}/budget-policy")
def change_project_policy(
    project_id: str,
    body: PolicyBody,
    http: Request,
    ctx: Annotated[CommandContext, Depends(command_context)],
) -> Response:
    return _post(project_id, body, http, ctx)


@router.post("/api/v1/budget-policy")
def change_global_policy(
    body: PolicyBody,
    http: Request,
    actor: Annotated[Actor, Depends(writer)],
) -> Response:
    return _post(None, body, http, _context(None, http, actor))
