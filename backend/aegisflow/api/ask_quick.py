"""Lệnh bảng nhanh Ask Manager."""

from fastapi import APIRouter, Request

from aegisflow.api.ask_manager import Writer, _id, _record
from aegisflow.api.budget_policy import _context
from aegisflow.api.commands import run_command
from aegisflow.ask_manager import quick

router = APIRouter()


@router.post("/api/v1/ask-manager/quick")
def quick_answer(body: quick.AskQuick, http: Request, actor: Writer):
    ctx = _context(None, http, actor)
    identity = _id(actor, "ask-quick", ctx.idempotency_key)
    scope, result = quick.prepare(ctx.engine, http.app.state, actor.id, identity, body)

    def handle(conn):
        return _record(quick.save(conn, actor.id, identity, body, scope, result))

    return run_command(ctx, "ask-quick", identity, body, handle, replay=handle)
