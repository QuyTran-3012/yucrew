"""Theo dõi một câu hỏi và kiểm lại nguồn trước mỗi khối."""

import asyncio
import json
from collections.abc import AsyncGenerator
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.encoders import jsonable_encoder
from starlette.concurrency import run_in_threadpool
from starlette.types import Receive, Scope, Send

from aegisflow.api.ask_manager import AskQuestionView
from aegisflow.api.errors import ApiError, database_unavailable
from aegisflow.api.security import require_actor
from aegisflow.api.sessions import Actor
from aegisflow.api.stream import EventResponse, _message
from aegisflow.ask_manager import reading

router = APIRouter()

POLL_SECONDS = 1  # câu trả lời không phát sự kiện, nên đọc dày hơn luồng sự kiện chung


def _read(request: Request, actor_id: str, identity: str):
    with request.app.state.engine.connect() as conn:
        return reading.question(conn, actor_id, identity)


def _event(kind: str, data: dict) -> str:
    return f"event: {kind}\ndata: {json.dumps(jsonable_encoder(data), separators=(',', ':'))}\n\n"


class AskResponse(EventResponse):
    def __init__(self, request: Request, actor: Actor, identity: str, initial: dict) -> None:
        super().__init__(request, "", ((), None, 0))
        self.actor, self.identity, self.initial = actor, identity, initial

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            counts = self.request.app.state.ask_stream_counts
            counts[self.actor.id] -= 1
            if not counts[self.actor.id]:
                del counts[self.actor.id]

    async def _events(self, subscriber: asyncio.Event) -> AsyncGenerator[str, None]:
        state = self.request.app.state
        loop = asyncio.get_running_loop()
        interval = min(state.stream_poll_interval, POLL_SECONDS)
        output = loop.time()
        previous = None
        item = self.initial
        while not self.hub.stopped.is_set():
            current = (item["state"], item["reason"])
            if current != previous:
                yield _event("state", {"state": current[0], "reason": current[1]})
                previous = current
                output = loop.time()
            if current[0] in ("failed", "cancelled"):
                return
            if current[0] == "done":
                count = len(item["answer"]["blocks"]) if item["answer"] else 0
                for index in range(count):
                    item, ending = await self._again()
                    if ending is not None:
                        yield ending
                        return
                    yield _event("block", {"index": index, "block": item["answer"]["blocks"][index]})
                item, ending = await self._again()
                yield ending or _event("answer", AskQuestionView.model_validate(item).model_dump(mode="json"))
                return
            if loop.time() - output >= state.stream_heartbeat_interval:
                yield ": keep-alive\n\n"
                output = loop.time()
            try:
                await asyncio.wait_for(subscriber.wait(), interval)
            except TimeoutError:
                pass
            subscriber.clear()
            try:
                fresh, ending = await self._again()
            except Exception as error:
                if database_unavailable(error) is None:
                    raise
                continue
            if ending is not None:
                yield ending
                return
            item = fresh

    async def _again(self) -> tuple[dict, str | None]:
        """Kiểm lại phiên, quyền và nguồn ở luồng phụ; có thông điệp kết thúc thì không phát gì thêm."""

        def read() -> tuple[dict, str | None]:
            if self.request.app.state.sessions.peek(self.request.state.token) is None:
                return {}, _message("closed", "session_ended")
            try:
                item = _read(self.request, self.actor.id, self.identity)
            except ApiError as error:
                if error.status != 404:
                    raise
                item = None
            if item is None or item["hidden"]:
                return {}, _event("hidden", {"id": self.identity})
            return item, None

        return await run_in_threadpool(read)


@router.get("/api/v1/ask-manager/questions/{identity}/events")
async def events(
    identity: str, request: Request, actor: Annotated[Actor, Depends(require_actor)]
) -> AskResponse:
    item = await run_in_threadpool(_read, request, actor.id, identity)
    if item["hidden"]:
        raise ApiError(404, "not_found", "Not found")
    counts = getattr(request.app.state, "ask_stream_counts", None)
    if counts is None:
        counts = request.app.state.ask_stream_counts = {}
    if counts.get(actor.id, 0) >= 3:
        raise ApiError(429, "too_many_streams", "Too many streams")
    counts[actor.id] = counts.get(actor.id, 0) + 1
    return AskResponse(request, actor, identity, item)
