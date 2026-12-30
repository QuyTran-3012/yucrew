import time
from typing import Any

import pytest
from sqlalchemy import select, update

from aegisflow.db import tables as t
from aegisflow.runtime.activity import KEEP, MAX_LABEL, Activity, ActivityLog
from aegisflow.runtime.output import ToolOutput
from tests.orchestration.conftest import *  # noqa: F403
from tests.runtime.test_broker import CountingSandbox, call, running


def _commands(engine, attempt_id) -> Any:
    with engine.connect() as conn:
        return conn.scalar(select(t.attempt.c.commands).where(t.attempt.c.id == attempt_id))


@pytest.fixture
def attempt(engine, task_run_seed):
    with engine.begin() as conn:
        task_run_seed(conn)
        row = conn.execute(select(t.attempt).order_by(t.attempt.c.started_at.desc())).first()
        assert row is not None
        conn.execute(update(t.attempt).where(t.attempt.c.id == row.id).values(ended_at=None, commands=None))
    return row


def test_running_command_is_visible_then_finishes_in_place(engine, attempt):
    log = ActivityLog(engine, attempt.project_id, attempt.id)
    log(Activity("one", "$ npm test", 100.0))
    first = _commands(engine, attempt.id)
    assert first == [
        {
            "command": "$ npm test",
            "result": None,
            "exitCode": None,
            "durationSeconds": None,
            "startedAt": "1970-01-01T00:01:40+00:00",
        }
    ]
    log(Activity("one", "$ npm test", 100.0, exit_code=1, ended=102.5))
    assert [(c["exitCode"], c["durationSeconds"]) for c in _commands(engine, attempt.id)] == [(1, 2.5)]


def test_labels_are_masked_short_and_the_list_is_bounded(engine, attempt):
    log = ActivityLog(engine, attempt.project_id, attempt.id)
    secret = "AKIA" + "ABCDEFGHIJKLMNOP"
    log(Activity("secret", f"$ export AWS={secret}\nnext", 1.0))
    log(Activity("long", "$ " + "x" * 5000, 2.0))
    shown = _commands(engine, attempt.id)
    assert secret not in str(shown) and "next" in shown[0]["command"]
    assert len(shown[1]["command"]) == MAX_LABEL
    for n in range(KEEP + 5):
        log(Activity(str(n), f"read {n}", 3.0))
    assert [c["command"] for c in _commands(engine, attempt.id)] == [f"read {n}" for n in range(5, KEEP + 5)]


def test_an_ended_attempt_is_not_rewritten(engine, attempt):
    with engine.begin() as conn:
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.id == attempt.id)
            .values(ended_at=attempt.started_at, commands=[{"command": "kept"}])
        )
    ActivityLog(engine, attempt.project_id, attempt.id)(Activity("late", "$ late", 1.0))
    assert _commands(engine, attempt.id) == [{"command": "kept"}]


def test_broker_reports_each_tool_before_and_after_without_content():
    seen: list[Activity] = []
    with running(allow_write=True, on_activity=seen.append) as (_, client, _, receipts, _):
        call(client, "run_command", {"argv": ["npm", "test"], "timeout_s": 5})
        call(client, "write_file", {"path": "a.ts", "content": "canary"})
        call(client, "read_file", {"path": "b.ts"})
    assert [a.label for a in seen[::2]] == ["$ npm test", "write a.ts", "read b.ts"]
    assert [a.id for a in seen[::2]] == [a.id for a in seen[1::2]]
    assert all(a.ended is None for a in seen[::2]) and all(a.ended is not None for a in seen[1::2])
    assert [a.exit_code for a in seen[1::2]] == [3, 0, 0]
    assert "canary" not in str(seen) and len(receipts) == 3


def test_a_timed_out_command_is_not_shown_as_passed():
    seen: list[Activity] = []
    timed = CountingSandbox(ToolOutput(None, "partial", "", True, False))
    with running(timed, on_activity=seen.append) as (_, client, *_):
        call(client, "run_command", {"argv": ["sleep"], "timeout_s": 1})
    assert (seen[1].exit_code, seen[1].error) == (1, "timed_out")


def test_a_broken_log_does_not_stop_the_run():
    def broken(_: Activity) -> None:
        raise RuntimeError("database down")

    started = time.monotonic()
    with running(on_activity=broken) as (_, client, sandbox, receipts, _):
        response = call(client, "run_command", {"argv": ["x"], "timeout_s": 5})
    assert not response["result"].get("isError", False)
    assert sandbox.calls == 1 and len(receipts) == 1 and time.monotonic() - started < 30
