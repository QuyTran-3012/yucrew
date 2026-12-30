"""LISTEN chỉ đánh thức; mỗi subscriber giữ tối đa một cờ chờ."""

import asyncio
from contextlib import suppress

import psycopg
from psycopg.conninfo import make_conninfo
from sqlalchemy.engine import make_url

from aegisflow.events import CHANNEL


class EventHub:
    def __init__(self, engine_url: str) -> None:
        url = make_url(engine_url)
        options = url.translate_connect_args(username="user", database="dbname") | dict(url.query)
        self._conninfo = make_conninfo(
            **{
                key: ",".join(value) if isinstance(value, tuple) else str(value)
                for key, value in options.items()
            }
        )
        self._subscribers: set[asyncio.Event] = set()
        self._task: asyncio.Task[None] | None = None
        self.stopped = asyncio.Event()
        self.backend_pid: int | None = None

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    def subscribe(self) -> asyncio.Event:
        subscriber = asyncio.Event()
        self._subscribers.add(subscriber)
        return subscriber

    def unsubscribe(self, subscriber: asyncio.Event) -> None:
        self._subscribers.discard(subscriber)

    def wake(self) -> None:
        for subscriber in self._subscribers:
            subscriber.set()

    def start(self) -> None:
        self.stopped.clear()
        self._task = asyncio.create_task(self._listen())

    async def stop(self) -> None:
        self.stopped.set()
        self.wake()
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _listen(self) -> None:
        while True:
            try:
                async with await psycopg.AsyncConnection.connect(
                    self._conninfo,
                    autocommit=True,
                    connect_timeout=1,
                    application_name="aegisflow_event_hub",
                ) as conn:
                    await conn.execute(f"LISTEN {CHANNEL}")
                    self.backend_pid = conn.info.backend_pid
                    self.wake()
                    async for _ in conn.notifies():
                        self.wake()
            except (psycopg.Error, OSError):
                pass
            finally:
                self.backend_pid = None
            await asyncio.sleep(1)
