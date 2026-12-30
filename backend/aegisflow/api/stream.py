"""SSE phát lại từ Postgres, không giữ kết nối khi chờ."""

import asyncio
import json
import re
from collections.abc import AsyncGenerator
from datetime import datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy import Connection, Engine, delete, func, select
from starlette.concurrency import run_in_threadpool
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from aegisflow.api.errors import ApiError, database_unavailable
from aegisflow.api.event_hub import EventHub
from aegisflow.api.security import require_actor, require_project
from aegisflow.api.sessions import Actor
from aegisflow.contracts.execution import StreamEvent
from aegisflow.db.tables import event, stream_counter

router = APIRouter()
Page = tuple[tuple[StreamEvent, ...], str | None, int]


def _cursor(request: Request) -> int | None:
    raw = request.headers.get("last-event-id", request.query_params.get("after"))
    if raw is None:
        return None
    if re.fullmatch(r"[0-9]+", raw) is None or len(raw.lstrip("0")) > 19:
        raise ApiError(422, "invalid_cursor", "Invalid event cursor")
    value = int(raw.lstrip("0") or "0")
    if value >= 2**63:
        raise ApiError(422, "invalid_cursor", "Invalid event cursor")
    return value


def _read(engine: Engine, project_id: str, cursor: int | None, actor: Actor | None = None) -> Page:
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
        if actor is not None:
            require_project(actor, project_id, conn)
        last = int(
            conn.execute(
                select(stream_counter.c.last_seq).where(stream_counter.c.project_id == project_id)
            ).scalar_one()
        )
        cursor = last if cursor is None else cursor
        first = conn.scalar(select(func.min(event.c.stream_seq)).where(event.c.project_id == project_id))
        reason = None
        if cursor > last:
            reason = "cursor_ahead"
        elif cursor < last and (first is None or first > cursor + 1):
            reason = "cursor_expired"
        if reason:
            return (), reason, cursor
        columns = tuple(event.c[name] for name in StreamEvent.model_fields)
        rows = conn.execute(
            select(*columns)
            .where(event.c.project_id == project_id, event.c.stream_seq > cursor)
            .order_by(event.c.stream_seq)
            .limit(500)
        ).mappings()
        return tuple(StreamEvent.model_validate(row) for row in rows), None, cursor


def _live(request: Request, project_id: str) -> bool:
    actor = request.app.state.sessions.peek(request.state.token)
    if actor is None:
        return False
    try:
        with request.app.state.engine.connect() as conn:
            require_project(actor, project_id, conn)
    except ApiError as error:
        if error.status == 404:
            return False
        raise
    return True


def _message(kind: str, reason: str) -> str:
    return f"event: {kind}\ndata: {json.dumps({'reason': reason}, separators=(',', ':'))}\n\n"


class EventResponse(StreamingResponse):
    """Giải phóng đăng ký cả khi send lỗi hoặc generator bị hủy."""

    def __init__(self, request: Request, project_id: str, page: Page) -> None:
        self.hub: EventHub = request.app.state.event_hub
        self.request, self.project_id, self.page = request, project_id, page
        super().__init__(
            content=iter(()),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-store",
                "X-Accel-Buffering": "no",
            },
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        subscriber = self.hub.subscribe()
        body = self._events(subscriber)
        self.body_iterator = body
        delivery = asyncio.create_task(super().__call__(scope, receive, send))
        stopping = asyncio.create_task(self.hub.stopped.wait())
        try:
            done, _ = await asyncio.wait((delivery, stopping), return_when=asyncio.FIRST_COMPLETED)
            if delivery in done:
                await delivery
            else:
                try:
                    await asyncio.wait_for(delivery, 1)
                except TimeoutError:
                    pass
        finally:
            delivery.cancel()
            stopping.cancel()
            await asyncio.gather(delivery, stopping, return_exceptions=True)
            try:
                await body.aclose()
            finally:
                self.hub.unsubscribe(subscriber)

    async def _events(self, subscriber: asyncio.Event) -> AsyncGenerator[str, None]:
        state = self.request.app.state
        loop = asyncio.get_running_loop()
        page, reason, cursor = self.page
        checked = output = loop.time()
        next_read = checked + state.stream_poll_interval
        while not self.hub.stopped.is_set():
            now = loop.time()
            if now - checked >= state.stream_session_interval:
                try:
                    live = await run_in_threadpool(_live, self.request, self.project_id)
                except Exception as error:
                    if database_unavailable(error) is None:
                        raise
                    live = None
                if live is False:
                    yield _message("closed", "session_ended")
                    return
                checked = now
            if reason:
                yield _message("resync", reason)
                return
            for item in page:
                yield f"id: {item.stream_seq}\nevent: change\ndata: {item.model_dump_json()}\n\n"
                cursor = item.stream_seq
                output = loop.time()
            full = len(page) == 500
            page = ()
            now = loop.time()
            if full or subscriber.is_set() or now >= next_read:
                subscriber.clear()
                try:
                    page, reason, _ = await run_in_threadpool(_read, state.engine, self.project_id, cursor)
                except Exception as error:
                    if database_unavailable(error) is None:
                        raise
                next_read = loop.time() + state.stream_poll_interval
                continue
            if now - output >= state.stream_heartbeat_interval:
                yield ": keep-alive\n\n"
                output = loop.time()
            deadline = min(
                next_read, checked + state.stream_session_interval, output + state.stream_heartbeat_interval
            )
            try:
                await asyncio.wait_for(subscriber.wait(), max(0, deadline - loop.time()))
            except TimeoutError:
                pass


@router.get("/api/v1/projects/{project_id}/events")
async def events(
    project_id: str, request: Request, actor: Annotated[Actor, Depends(require_actor)]
) -> EventResponse:
    cursor = _cursor(request)
    page = await run_in_threadpool(_read, request.app.state.engine, project_id, cursor, actor)
    return EventResponse(request, project_id, page)


def prune_events(conn: Connection, *, keep_days: int = 30, now: datetime) -> int:
    """Giữ event mới nhất mỗi project dù đã quá hạn."""
    newest = (
        select(event.c.project_id, func.max(event.c.stream_seq).label("seq"))
        .group_by(event.c.project_id)
        .subquery()
    )
    result = conn.execute(
        delete(event).where(
            event.c.created_at < now - timedelta(days=keep_days),
            event.c.project_id == newest.c.project_id,
            event.c.stream_seq < newest.c.seq,
        )
    )
    return result.rowcount
