import asyncio

import pytest


# Thay port và hợp đồng bằng tài nguyên thật của ứng dụng.
async def load(port, key):
    try:
        if not key:
            raise ValueError("missing key")
        return await port.read(key)
    finally:
        await port.close()


class Port:
    def __init__(self):
        self.closed = False
        self.started = asyncio.Event()
        self.wait = False

    async def read(self, key):
        self.started.set()
        if self.wait:
            await asyncio.Event().wait()
        return f"value:{key}"

    async def close(self):
        self.closed = True


@pytest.fixture
def anyio_backend():
    return "asyncio"


# Thay giá trị mong đợi và trường hợp từ chối theo hợp đồng.
@pytest.mark.anyio
async def test_result():
    port = Port()
    assert await load(port, "a") == "value:a"
    assert port.closed


@pytest.mark.anyio
async def test_refusal():
    port = Port()
    with pytest.raises(ValueError):
        await load(port, "")
    assert port.closed


@pytest.mark.anyio
async def test_cancellation_closes_resource():
    port = Port()
    port.wait = True
    task = asyncio.create_task(load(port, "a"))
    await port.started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert port.closed
