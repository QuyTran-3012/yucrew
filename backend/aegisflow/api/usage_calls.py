"""Danh sách lượt gọi theo nhóm usage."""

from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request

from aegisflow.api.ask_usage import load_ask_calls
from aegisflow.api.errors import ApiError
from aegisflow.api.paging import decode_cursor, encode_cursor
from aegisflow.api.security import require_actor
from aegisflow.api.sessions import Actor
from aegisflow.api.usage_views import group_key, load_calls
from aegisflow.api.views import View
from aegisflow.usage.cost import price

router = APIRouter()


class Call(View):
    source: Literal["stage", "ask_manager"]
    recordId: str | None
    projectId: str | None
    requestId: str | None
    requestKey: str | None
    taskKey: str | None
    stageId: str | None
    attemptId: str | None
    generation: int | None
    cli: str | None
    provider: str | None
    model: str | None
    observedAt: datetime | None
    input: int | None
    cacheRead: int | None
    cacheWrite: int | None
    output: int | None
    complete: bool
    cost: str | None
    currency: str | None
    reservationStatus: str | None


class CallPage(View):
    items: tuple[Call, ...]
    nextCursor: str | None


@router.get("/api/v1/projects/{project_id}/usage/calls")
def usage_calls(
    project_id: str,
    http: Request,
    actor: Annotated[Actor, Depends(require_actor)],
    by: str,
    key: str,
    from_date: Annotated[str | None, Query(alias="from")] = None,
    to: str | None = None,
    cursor: str | None = None,
    limit: int = 50,
) -> CallPage:
    calls, tariffs = load_calls(project_id, http, actor, by, from_date, to)
    calls.extend(load_ask_calls(project_id, http, from_date, to))
    if not 1 <= limit <= 200:
        raise ApiError(422, "invalid_limit", "The limit is not valid")
    zone = http.app.state.budget_policy.timezone
    calls = [(row, record) for row, record in calls if group_key(row, record, by, zone)[0] == (key or None)]

    def order(pair):
        row, record = pair
        stamp = (record.observed_at if record else None) or row.ended_at or row.started_at
        return stamp.astimezone(UTC).isoformat(), (
            ("m:" if getattr(row, "source", "stage") == "ask_manager" else "r:") + row.record_id
            if row.record_id
            else "a:" + row.attempt_id
        )

    calls.sort(key=order, reverse=True)
    if cursor is not None:
        try:
            marker = decode_cursor(cursor)
            stamp = datetime.fromisoformat(marker[0])
            if stamp.utcoffset() is None:
                raise ValueError
        except ValueError:
            raise ApiError(422, "invalid_cursor", "The cursor is not valid") from None
        calls = [pair for pair in calls if order(pair) < marker]
    selected = calls[:limit]
    result = []
    for row, record in selected:
        cost = price(record, tariffs) if record else None
        result.append(
            Call(
                source=getattr(row, "source", "stage"),
                recordId=row.record_id,
                projectId=row.project_id,
                requestId=row.request_id,
                requestKey=row.request_key,
                taskKey=row.task_key,
                stageId=row.stage_id,
                attemptId=row.attempt_id,
                generation=row.generation,
                cli=row.cli,
                provider=record.provider if record else getattr(row, "provider", None),
                model=record.model if record else row.model,
                observedAt=(record.observed_at if record else None) or row.ended_at,
                input=record.input_total if record else None,
                cacheRead=record.cache_read if record else None,
                cacheWrite=record.cache_write if record else None,
                output=record.output_total if record else None,
                complete=record is not None and record.total_status == "complete",
                cost=format(cost.amount, "f") if cost else None,
                currency=cost.currency if cost else None,
                reservationStatus=row.reservation_status,
            )
        )
    return CallPage(
        items=tuple(result), nextCursor=encode_cursor(*order(selected[-1])) if len(calls) > limit else None
    )
