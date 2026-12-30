"""Cấu hình lịch báo cáo."""

from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Request, Response
from pydantic import Field
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from aegisflow.api.budget_policy import _context
from aegisflow.api.commands import Conflict, Recorded, _fingerprint, check_version, lock_key, run_command
from aegisflow.api.security import require_actor, writer
from aegisflow.api.sessions import Actor
from aegisflow.ask_manager import access
from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of

router = APIRouter()


class AskScheduleBody(Contract):
    enabled: bool
    minuteOfDay: Annotated[int, Field(strict=True, ge=0, le=1439)]
    language: Literal["en", "vi"]
    revision: Annotated[int, Field(strict=True, ge=0)]


class AskScheduleView(Contract):
    enabled: bool
    minuteOfDay: int
    timezone: str
    language: Literal["en", "vi"]
    revision: int


def _id(actor: Actor, project: str | None) -> str:
    return f"ask-schedule:{actor.id}:{project or 'all'}"


def _row(conn, actor: Actor, project: str | None, *, lock: bool = False):
    query = select(t.ask_report_schedule).where(
        t.ask_report_schedule.c.actor_id == actor.id,
        t.ask_report_schedule.c.project_id.is_not_distinct_from(project),
    )
    return conn.execute(query.with_for_update() if lock else query).first()


@router.get("/api/v1/ask-manager/report-schedule", response_model=AskScheduleView)
def get_schedule(
    http: Request,
    response: Response,
    actor: Annotated[Actor, Depends(require_actor)],
    projectId: str | None = None,
):
    with http.app.state.engine.connect() as conn:
        access.resolve(conn, actor.id, projectId)
        row = _row(conn, actor, projectId)
    response.headers["ETag"] = etag_of(_id(actor, projectId), row.revision if row else 0)
    return AskScheduleView(
        enabled=row.enabled if row else False,
        minuteOfDay=row.minute_of_day if row else 480,
        timezone=http.app.state.budget_policy.timezone,
        language=row.language if row else "en",
        revision=row.revision if row else 0,
    )


@router.put("/api/v1/ask-manager/report-schedule")
def put_schedule(
    body: AskScheduleBody,
    http: Request,
    actor: Annotated[Actor, Depends(writer)],
    projectId: str | None = None,
):
    ctx = _context(projectId, http, actor)
    identity = _id(actor, projectId)
    fingerprint = _fingerprint(identity, body, ctx.if_match)

    def handle(conn):
        access.resolve(conn, actor.id, projectId)
        conn.execute(
            select(
                func.pg_advisory_xact_lock(lock_key(actor.id, projectId or "", "ask-schedule", "settings"))
            )
        )
        row = _row(conn, actor, projectId, lock=True)
        revision = row.revision if row else 0
        if failure := check_version(identity, body.revision, if_match=ctx.if_match, seen_revision=revision):
            return failure
        now = conn.scalar(select(func.clock_timestamp())) or datetime.now(UTC)
        timezone = http.app.state.budget_policy.timezone
        local = now.astimezone(ZoneInfo(timezone))
        schedule_id = row.id if row else str(uuid4())
        values = dict(
            enabled=body.enabled,
            minute_of_day=body.minuteOfDay,
            language=body.language,
            timezone=timezone,
            revision=revision + 1,
        )
        if row:
            conn.execute(
                update(t.ask_report_schedule)
                .where(t.ask_report_schedule.c.id == schedule_id)
                .values(**values)
            )
        else:
            conn.execute(
                insert(t.ask_report_schedule).values(
                    id=schedule_id, actor_id=actor.id, project_id=projectId, **values
                )
            )
        if (
            body.enabled
            and (row is None or not row.enabled or row.minute_of_day != body.minuteOfDay)
            and local.hour * 60 + local.minute >= body.minuteOfDay
        ):
            conn.execute(
                insert(t.ask_report_run)
                .values(schedule_id=schedule_id, period=local.date())
                .on_conflict_do_nothing()
            )
        value = {"revision": revision + 1}
        conn.execute(
            insert(t.audit_log).values(
                actor_id=actor.id,
                project_id=projectId,
                action="ask_schedule.command",
                detail={
                    "key": ctx.idempotency_key,
                    "fingerprint": fingerprint,
                    "enabled": body.enabled,
                    "minuteOfDay": body.minuteOfDay,
                    "value": value,
                },
            )
        )
        return Recorded(value)

    def replay(conn):
        detail = conn.scalar(
            select(t.audit_log.c.detail).where(
                t.audit_log.c.actor_id == actor.id,
                t.audit_log.c.project_id.is_(None),
                t.audit_log.c.action == "ask_schedule.command",
                t.audit_log.c.detail["key"].astext == ctx.idempotency_key,
            )
        )
        if detail is None:
            return None
        same = detail["fingerprint"] == fingerprint
        return Recorded(detail["value"]) if same else Conflict("idempotency_conflict")

    return run_command(
        ctx, "ask-schedule", identity, body, handle, replay=replay if projectId is None else None
    )
