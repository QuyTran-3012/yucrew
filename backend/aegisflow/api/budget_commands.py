"""Lệnh ngân sách và danh sách khoản giữ theo project."""

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import Field
from sqlalchemy import and_, select, update
from starlette.responses import Response

from aegisflow.api.commands import (
    CommandContext,
    Conflict,
    Recorded,
    check_version,
    command_context,
    run_command,
)
from aegisflow.api.decisions import change, lock_row, missing
from aegisflow.api.errors import ApiError
from aegisflow.api.paging import page
from aegisflow.api.security import require_actor, require_project
from aegisflow.api.sessions import Actor
from aegisflow.context import agent_pins
from aegisflow.contracts.base import Contract, Revision
from aegisflow.db import tables as t
from aegisflow.events import append_event
from aegisflow.usage.funds import lock_rows, make_fund
from aegisflow.usage.reserve import resolve

router = APIRouter()
_PREFIX = "/api/v1/projects/{project_id}"


# Số lớn nhất JavaScript giữ chính xác; cũng nằm trong bigint của Postgres.
_MAX_TOKENS = 2**53 - 1


class BudgetBody(Contract):
    limitTokens: Annotated[int, Field(strict=True, ge=1, le=_MAX_TOKENS)] | None = None
    limitMinutes: Annotated[int, Field(strict=True, ge=1, le=2**31 - 1)] | None = None
    revision: Revision


class ResolveBody(Contract):
    actualTokens: Annotated[int, Field(strict=True, ge=0, le=_MAX_TOKENS)] | None


class ReservationView(Contract):
    id: str
    requestId: str | None
    attemptId: str | None
    stageId: str | None
    reserved: int
    spent: int
    held: int
    pendingSince: datetime | None


class ReservationPage(Contract):
    items: tuple[ReservationView, ...]
    nextCursor: str | None


@router.post(_PREFIX + "/requests/{request_id}/budget")
def raise_budget(
    request_id: str, body: BudgetBody, http: Request, ctx: Annotated[CommandContext, Depends(command_context)]
) -> Response:
    with http.app.state.engine.connect() as conn:
        require_project(ctx.actor, ctx.project_id, conn)
    prepared = agent_pins.for_request(http.app.state.engine, ctx.project_id, request_id)
    registry = prepared.registry if prepared else http.app.state.registry
    version = prepared.version if prepared else None

    def handle(conn):
        if "\x00" in request_id:
            raise missing()
        initial = conn.execute(
            select(t.request).where(t.request.c.project_id == ctx.project_id, t.request.c.id == request_id)
        ).first()
        if initial is None:
            raise missing()
        budget = registry.workflows[initial.workflow].budget
        default_tokens = budget.max_tokens if budget else None
        default_minutes = budget.max_minutes if budget else None
        fund = lock_rows(
            conn, (make_fund("request", ctx.project_id, request_id, None, default_tokens),), create=True
        )[0]
        row = lock_row(conn, t.request, ctx.project_id, id=request_id)
        agent_pins.check_request_version(row, version)
        if failure := check_version(
            request_id, row.revision, if_match=ctx.if_match, seen_revision=body.revision
        ):
            return failure
        old_tokens = fund.limit_tokens
        old_minutes = row.budget_minutes if row.budget_minutes is not None else default_minutes
        if body.limitTokens is None and body.limitMinutes is None:
            raise ApiError(422, "budget_empty", "A limit is required")
        if body.limitTokens is not None and (
            (old_tokens is not None and body.limitTokens <= old_tokens)
            or body.limitTokens < fund.spent_tokens + fund.held_tokens
        ):
            raise ApiError(422, "budget_not_raised", "The limit must be raised")
        if body.limitMinutes is not None and old_minutes is not None and body.limitMinutes <= old_minutes:
            raise ApiError(422, "budget_not_raised", "The limit must be raised")
        if body.limitTokens is not None:
            conn.execute(
                update(t.budget_fund)
                .where(t.budget_fund.c.id == fund.id)
                .values(limit_tokens=body.limitTokens)
            )
        change(
            conn,
            t.request,
            row,
            budget_minutes=body.limitMinutes if body.limitMinutes is not None else row.budget_minutes,
        )
        append_event(
            conn,
            ctx.project_id,
            "budget.raised",
            {
                "requestId": request_id,
                "oldTokens": old_tokens,
                "newTokens": body.limitTokens if body.limitTokens is not None else old_tokens,
                "oldMinutes": old_minutes,
                "newMinutes": body.limitMinutes if body.limitMinutes is not None else old_minutes,
            },
            actor_id=ctx.actor.id,
        )
        return Recorded({"requestId": request_id, "revision": row.revision + 1})

    return run_command(ctx, "budget", f"requests/{request_id}/budget", body, handle)


@router.get(_PREFIX + "/reservations", response_model=ReservationPage)
def reservations(
    project_id: str,
    http: Request,
    actor: Annotated[Actor, Depends(require_actor)],
    status: Literal["pending", "held", "settled"] | None = None,
    cursor: str | None = None,
    limit: int = 50,
) -> ReservationPage:
    if "\x00" in project_id:
        raise missing()
    with http.app.state.engine.connect() as conn:
        require_project(actor, project_id, conn)
        r, a, s = t.reservation, t.attempt, t.stage_run
        query = (
            select(r, s.c.stage_id)
            .outerjoin(a, and_(a.c.project_id == r.c.project_id, a.c.id == r.c.attempt_id))
            .outerjoin(s, and_(s.c.project_id == a.c.project_id, s.c.id == a.c.stage_run_id))
            .where(r.c.project_id == project_id)
        )
        if status is not None:
            query = query.where(r.c.status == status)
        rows, next_cursor = page(
            conn, query, r.c.created_at, r.c.id, cursor=cursor, limit=limit, descending=True
        )
        return ReservationPage(
            items=tuple(
                ReservationView(
                    id=row.id,
                    requestId=row.request_id,
                    attemptId=row.attempt_id,
                    stageId=row.stage_id,
                    reserved=row.reserved_tokens,
                    spent=row.spent_tokens,
                    held=max(row.reserved_tokens - row.spent_tokens, 0) if row.status != "settled" else 0,
                    pendingSince=row.pending_since,
                )
                for row in rows
            ),
            nextCursor=next_cursor,
        )


@router.post(_PREFIX + "/reservations/{reservation_id}/resolve")
def resolve_reservation(
    reservation_id: str,
    body: ResolveBody,
    http: Request,
    ctx: Annotated[CommandContext, Depends(command_context)],
) -> Response:
    def handle(conn):
        if "\x00" in reservation_id:
            raise missing()
        try:
            result = resolve(
                conn,
                ctx.project_id,
                reservation_id,
                body.actualTokens,
                actor_id=ctx.actor.id,
                defaults=http.app.state.budget_policy,
            )
        except LookupError:
            raise missing() from None
        except ValueError:
            return Conflict("reservation_not_pending")
        return Recorded(result.model_dump(mode="json"))

    return run_command(ctx, "resolve-reservation", f"reservations/{reservation_id}/resolve", body, handle)
