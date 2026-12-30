# library-expected: cases/02_test.py::test_cancel_stops_worker_and_closes_connection
import asyncio
from contextlib import suppress

import pytest

from sample import Connection, consume


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_cancel_stops_worker_and_closes_connection():
    queue, connection, busy = asyncio.Queue(), Connection(), asyncio.Event()

    async def handle(item):
        if item == "bad":
            raise ValueError(item)
        busy.set()
        await asyncio.Event().wait()

    queue.put_nowait("bad")
    queue.put_nowait("slow")
    task = asyncio.create_task(consume(queue, handle, connection))
    try:
        await busy.wait()
        assert len(connection.errors) == 1
        task.cancel()
        await asyncio.wait({task}, timeout=0)
        await asyncio.sleep(0)
        assert task.cancelled() and connection.closed
    finally:
        while not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await asyncio.sleep(0)
