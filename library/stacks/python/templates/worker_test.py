# library-expected: templates/worker_test.py::test_worker
import asyncio
import pytest
from sample import run


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_worker() -> None:
    seen: list[int] = []
    async def process(item: int) -> None:
        if item == 2:
            raise ValueError("bad")
        seen.append(item)
    failed = await run((1, 2, 3), process, 2, 1.0)
    assert sorted(seen) == [1, 3]
    assert len(failed) == 1
    assert failed[0][0] == 2 and isinstance(failed[0][1], ValueError)
    with pytest.raises(ValueError):
        await run((1,), process, 0, 1.0)
    active = peak = 0
    async def count(item: int) -> None:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0)
        active -= 1
    assert await run(tuple(range(6)), count, 2, 1.0) == []
    assert peak == 2
    started = asyncio.Event()
    stopped = asyncio.Event()
    async def blocked(item: int) -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()
    task = asyncio.create_task(run((1,), blocked, 1, 10.0))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stopped.is_set()
