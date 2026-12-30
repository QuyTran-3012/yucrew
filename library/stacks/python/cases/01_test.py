# library-expected: cases/01_test.py::test_heartbeat_runs_while_report_is_read
import asyncio
import json

import pytest

from sample import daily_totals


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_heartbeat_runs_while_report_is_read(tmp_path):
    path = tmp_path / "report.json"
    path.write_text(json.dumps([{"store": "a", "amount": 2}, {"store": "a", "amount": 3}]))
    events = []
    asyncio.get_running_loop().call_soon(events.append, "heartbeat")
    totals = await daily_totals(path)
    events.append("done")
    assert totals == {"a": 5}
    assert events == ["heartbeat", "done"]
