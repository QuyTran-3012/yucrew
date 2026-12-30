import asyncio
import http.client
import socket
import threading
import time

import pytest
import uvicorn
from sqlalchemy import create_engine, func, insert, select, update

from aegisflow.api.app import create_app
from aegisflow.api.event_hub import EventHub
from aegisflow.api.sessions import COOKIE
from aegisflow.db import tables
from aegisflow.events import append_event


def wait_for(predicate, timeout=2):
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "condition timed out"
        threading.Event().wait(0.005)


@pytest.fixture
def live(settings, engine, clock, signed_in, client):
    stream_engine = create_engine(engine.url, pool_size=5, max_overflow=0, pool_pre_ping=True)
    app = create_app(
        settings,
        stream_engine,
        clock=clock,
        stream_poll_interval=0.05,
        stream_session_interval=0.05,
        stream_heartbeat_interval=0.08,
    )
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    server = uvicorn.Server(uvicorn.Config(app, log_level="critical", lifespan="on"))
    loops = []

    async def serve():
        loops.append(asyncio.get_running_loop())
        await server.serve(sockets=[sock])

    thread = threading.Thread(target=lambda: asyncio.run(serve()), daemon=True)
    thread.start()
    wait_for(lambda: server.started)
    headers = {
        "Host": settings.console_origin.split("//")[1],
        "Cookie": f"{COOKIE}={client.cookies.get(COOKIE)}",
    }
    opened = []

    def open_stream(project=None, query="", *, path=None, **extra):
        conn = http.client.HTTPConnection("127.0.0.1", sock.getsockname()[1], timeout=2)
        conn.request("GET", path or f"/api/v1/projects/{project}/events{query}", headers=headers | extra)
        response = conn.getresponse()
        opened.append((conn, response))
        return response

    def close_stream(response):
        for conn, opened_response in opened:
            if opened_response is response:
                conn.close()
                response.close()

    yield app, open_stream, server, loops[0], close_stream
    for conn, response in opened:
        conn.close()
        response.close()
    server.should_exit = True
    thread.join(2)
    assert not thread.is_alive()
    sock.close()
    stream_engine.dispose()


def emit(engine, project, count=1, **values):
    with engine.begin() as conn:
        if count > 10:
            last = conn.execute(
                update(tables.stream_counter)
                .where(tables.stream_counter.c.project_id == project)
                .values(last_seq=tables.stream_counter.c.last_seq + count)
                .returning(tables.stream_counter.c.last_seq)
            ).scalar_one()
            conn.execute(
                insert(tables.event),
                [
                    dict(
                        project_id=project,
                        stream_seq=seq,
                        schema_version="1",
                        type="request.changed",
                        payload={},
                    )
                    for seq in range(last - count + 1, last + 1)
                ],
            )
            conn.execute(select(func.pg_notify("aegisflow_event", "")))
        else:
            for _ in range(count):
                append_event(conn, project, "request.changed", {}, actor_id=None)
        if values:
            conn.execute(update(tables.event).where(tables.event.c.project_id == project).values(**values))


def test_notifications_are_coalesced_and_unsubscribe_is_idempotent(database_url):
    async def check():
        hub = EventHub(database_url)
        subscriber = hub.subscribe()
        for _ in range(1200):
            hub.wake()
        assert subscriber.is_set()
        subscriber.clear()
        assert not subscriber.is_set()
        assert hub.subscriber_count == 1
        hub.unsubscribe(subscriber)
        hub.unsubscribe(subscriber)
        assert hub.subscriber_count == 0

    asyncio.run(check())


def test_write_failure_and_cancellation_release_subscribers(app):
    from starlette.requests import ClientDisconnect, Request

    from aegisflow.api.stream import EventResponse
    from aegisflow.contracts.execution import StreamEvent

    async def check():
        hub = app.state.event_hub
        item = StreamEvent(project_id="project", stream_seq=1, schema_version="1", type="changed", payload={})
        scope = {"type": "http", "asgi": {"spec_version": "2.4"}, "app": app}

        async def receive():
            await asyncio.Event().wait()
            return {"type": "http.disconnect"}

        async def failed_send(message):
            if message["type"] == "http.response.body":
                raise OSError()

        response = EventResponse(Request(scope), "project", ((item,), None, 0))
        with pytest.raises(ClientDisconnect):
            await response(scope, receive, failed_send)
        assert hub.subscriber_count == 0
        sending = asyncio.Event()

        async def blocked_send(message):
            if message["type"] == "http.response.body":
                sending.set()
                await asyncio.Event().wait()

        response = EventResponse(Request(scope), "project", ((item,), None, 0))
        task = asyncio.create_task(response(scope, receive, blocked_send))
        await asyncio.wait_for(sending.wait(), 1)
        assert hub.subscriber_count == 1
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert hub.subscriber_count == 0

    asyncio.run(check())


def test_shutdown_cancels_a_blocked_write(app):
    from starlette.requests import Request

    from aegisflow.api.stream import EventResponse
    from aegisflow.contracts.execution import StreamEvent

    async def check():
        item = StreamEvent(project_id="project", stream_seq=1, schema_version="1", type="changed", payload={})
        scope = {"type": "http", "asgi": {"spec_version": "2.4"}, "app": app}
        sending = asyncio.Event()

        async def receive():
            await asyncio.Event().wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.body":
                sending.set()
                await asyncio.Event().wait()

        response = EventResponse(Request(scope), "project", ((item,), None, 0))
        task = asyncio.create_task(response(scope, receive, send))
        await asyncio.wait_for(sending.wait(), 1)
        await app.state.event_hub.stop()
        await asyncio.wait_for(task, 1.5)
        assert app.state.event_hub.subscriber_count == 0

    asyncio.run(check())
