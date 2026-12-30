"""Tạo báo cáo ngày, tuần và một request."""

from datetime import date
from typing import Literal

from fastapi import APIRouter, Request
from sqlalchemy import func, select

from aegisflow.api.ask_manager import Empty, Writer, _id, _record
from aegisflow.api.budget_policy import _context
from aegisflow.api.commands import run_command
from aegisflow.ask_manager import reports
from aegisflow.contracts.base import Contract
from aegisflow.usage.policy import day_of

router = APIRouter()


class AskReport(Contract):
    kind: Literal["day", "week", "request"]
    projectId: str | None
    requestKey: str | None
    language: Literal["en", "vi"]


@router.post("/api/v1/ask-manager/reports")
def create(body: AskReport, http: Request, actor: Writer):
    ctx = _context(None, http, actor)
    identity = _id(actor, "ask-report", ctx.idempotency_key)

    def handle(conn):
        now = conn.scalar(select(func.clock_timestamp()))
        assert now is not None
        return _record(
            reports.create(
                conn,
                actor.id,
                identity,
                kind=body.kind,
                project_id=body.projectId,
                request_key=body.requestKey,
                language=body.language,
                today=date.fromisoformat(day_of(http.app.state.budget_policy, now)),
                now=now,
            )
        )

    return run_command(ctx, "ask-report", identity, Empty(), handle, replay=handle)
