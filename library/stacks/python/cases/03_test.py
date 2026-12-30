# library-expected: cases/03_test.py::test_no_step_writes_after_the_order_failed
import asyncio

import pytest

from sample import place_order


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_no_step_writes_after_the_order_failed():
    waiting, release, stopped = asyncio.Event(), asyncio.Event(), asyncio.Event()
    written = []

    async def charge():
        await waiting.wait()
        raise ValueError("card declined")

    async def reserve_stock():
        try:
            waiting.set()
            await release.wait()
            written.append("stock")
        finally:
            stopped.set()

    async def notify():
        return None

    with pytest.raises((ValueError, ExceptionGroup)):
        await place_order(charge, reserve_stock, notify)
    release.set()
    await stopped.wait()
    assert written == []
