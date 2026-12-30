import asyncio
from threading import Event, Thread
from unittest.mock import MagicMock

import pytest
from sqlalchemy import select

from aegisflow.ask_manager import jobs
from aegisflow.db import tables as t
from aegisflow.orchestration import worker
from tests.ask_manager.test_jobs import question as question


def start(engine, answer):
    stopping = Event()
    cycle = jobs.AskCycle(engine, "chat-worker", answer)
    thread = Thread(target=cycle.run, args=(stopping.is_set,), daemon=True)
    thread.start()
    return stopping, thread


def test_cancel_running_revokes_callback(engine, question):
    from datetime import UTC, datetime

    question()
    with engine.begin() as conn:
        from sqlalchemy import update

        conn.execute(update(t.ask_conversation).values(expires_at=datetime(2099, 1, 1, tzinfo=UTC)))
    entered, cancelled, observed = Event(), Event(), Event()

    def answer(claimed, mine):
        entered.set()
        assert cancelled.wait(5)
        assert not mine()
        observed.set()

    stop, thread = start(engine, answer)
    try:
        assert entered.wait(5)
        with engine.begin() as conn:
            assert jobs.cancel(conn, "question")
        cancelled.set()
        assert observed.wait(5)
    finally:
        stop.set()
        cancelled.set()
        thread.join(5)
    assert not thread.is_alive()


def test_slow_answer_renews_beyond_initial_lease(engine, question):
    from datetime import UTC, datetime

    from sqlalchemy import update

    question()
    with engine.begin() as conn:
        conn.execute(update(t.ask_conversation).values(expires_at=datetime(2099, 1, 1, tzinfo=UTC)))
    entered, release, finished = Event(), Event(), Event()

    def answer(claimed, mine):
        entered.set()
        assert release.wait(40)
        assert mine()
        with engine.begin() as conn:
            assert jobs.finish(conn, claimed, answer={"blocks": []})
        finished.set()

    stop, thread = start(engine, answer)
    try:
        assert entered.wait(5)
        # Thời gian thật vượt lease đầu; helper phải gia hạn trong lúc callback chờ.
        assert not finished.wait(31)
        with engine.connect() as conn:
            lease = conn.scalar(select(t.ask_question.c.lease_expires_at))
            assert lease > datetime.now(UTC)
        assert jobs.recover(engine) == 0
        release.set()
        assert finished.wait(5)
    finally:
        stop.set()
        release.set()
        thread.join(5)
    assert not thread.is_alive()


def test_exception_metadata_and_failed(engine, question, caplog):
    from datetime import UTC, datetime

    from sqlalchemy import update

    question()
    with engine.begin() as conn:
        conn.execute(update(t.ask_conversation).values(expires_at=datetime(2099, 1, 1, tzinfo=UTC)))

    def answer(claimed, mine):
        raise ValueError("private question content")

    stop, thread = start(engine, answer)
    try:
        deadline = Event()
        row = None
        for _ in range(100):
            with engine.connect() as conn:
                row = conn.execute(select(t.ask_question)).one()
            if row.state == "failed":
                break
            deadline.wait(0.02)
        assert row is not None
        assert (row.state, row.reason) == ("failed", "internal_error")
    finally:
        stop.set()
        thread.join(5)
    assert "ask_answer ValueError question" in caplog.text
    assert "private question content" not in caplog.text


@pytest.mark.parametrize("enabled", [False, True])
def test_worker_chat_thread_independent_and_bounded_stop(monkeypatch, enabled):
    entered, release, observed_stop = Event(), Event(), Event()
    calls = []

    class Cycle(jobs.AskCycle):
        def __init__(self):
            pass

        def run(self, stopping):
            calls.append(Thread)
            entered.set()
            while not stopping():
                release.wait(0.005)
            observed_stop.set()
            release.wait(5)

    service = worker.WorkerService(
        MagicMock(),
        MagicMock(),
        MagicMock(),
        MagicMock(),
        MagicMock(),
        "",
        ask_cycle=Cycle() if enabled else None,
    )
    ticks = []
    monkeypatch.setattr(service, "tick", lambda: ticks.append(1) or 0)
    monkeypatch.setattr(worker, "_SIDE_THREAD_STOP_TIMEOUT", 0.05)

    def run(coroutine):
        coroutine.close()
        if enabled:
            assert entered.wait(3)
        assert ticks

    monkeypatch.setattr(asyncio, "run", run)
    try:
        service.run(False)
        if enabled:
            assert observed_stop.wait(1)
        assert bool(calls) == enabled
    finally:
        release.set()


def test_busy_stage_slots_chat_hang_heartbeat_and_stop(engine, question, monkeypatch):
    from datetime import UTC, datetime
    from time import monotonic

    from sqlalchemy import update

    from aegisflow.orchestration import health

    question()
    with engine.begin() as conn:
        conn.execute(update(t.ask_conversation).values(expires_at=datetime(2099, 1, 1, tzinfo=UTC)))
    slots_full, answered, release_answer = Event(), Event(), Event()
    release_stages, stages_done, lease_lost = Event(), Event(), Event()
    active = []
    runtime = MagicMock()

    def stage_run(*args, **kwargs):
        active.append(1)
        if len(active) == 3:
            slots_full.set()
        assert release_stages.wait(10)
        return "done"

    runtime.run.side_effect = stage_run

    def answer(claimed, mine):
        assert slots_full.wait(5)
        answered.set()
        assert release_answer.wait(10)
        if not mine():
            lease_lost.set()

    service = worker.WorkerService(
        engine,
        MagicMock(),
        MagicMock(),
        MagicMock(),
        MagicMock(),
        "",
        runtime=runtime,
        ask_cycle=jobs.AskCycle(engine, "chat", answer),
    )
    ticks = []

    def tick():
        with engine.begin() as conn:
            health.beat(conn, service.worker_id)
        ticks.append(1)
        return 0

    monkeypatch.setattr(service, "tick", tick)
    monkeypatch.setattr(worker, "_SIDE_THREAD_STOP_TIMEOUT", 0.1)

    class App:
        def __init__(self, **kwargs):
            self.stage = lambda project_id, run_id: None

        def task(self, **kwargs):
            def register(fn):
                self.stage = fn
                return fn

            return register

        def open_async(self):
            return self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def run_worker_async(self, **kwargs):
            assert kwargs["concurrency"] == 3
            tasks = [asyncio.create_task(asyncio.to_thread(self.stage, "p", str(i))) for i in range(3)]
            assert await asyncio.to_thread(answered.wait, 5)
            with engine.connect() as conn:
                assert (
                    conn.scalar(
                        select(t.worker_heartbeat.c.seen_at).where(
                            t.worker_heartbeat.c.worker_id == service.worker_id
                        )
                    )
                    is not None
                )
            release_stages.set()
            await asyncio.gather(*tasks)
            stages_done.set()
            # Callback vẫn treo nhưng stage hoàn tất, nhịp worker vẫn chạy.
            assert not release_answer.is_set()
            previous = len(ticks)
            deadline = monotonic() + 3
            while len(ticks) == previous and monotonic() < deadline:
                await asyncio.sleep(0.01)
            assert len(ticks) > previous
            service.stopping = True

    monkeypatch.setattr(worker.procrastinate, "App", App)
    began = monotonic()
    try:
        service.run(False)
        assert stages_done.is_set()
        assert monotonic() - began < 5
    finally:
        release_stages.set()
        release_answer.set()
    assert lease_lost.wait(5)


def test_lost_lease_revokes_callback(engine, question):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import update

    question()
    with engine.begin() as conn:
        conn.execute(update(t.ask_conversation).values(expires_at=datetime(2099, 1, 1, tzinfo=UTC)))
    entered, recovered, observed = Event(), Event(), Event()

    def answer(claimed, mine):
        entered.set()
        assert recovered.wait(5)
        assert not mine()
        observed.set()

    stop, thread = start(engine, answer)
    try:
        assert entered.wait(5)
        with engine.begin() as conn:
            conn.execute(
                update(t.ask_question).values(
                    lease_expires_at=datetime.now(UTC) - timedelta(seconds=1),
                )
            )
        assert jobs.recover(engine) == 1
        assert jobs.claim(engine, "replacement") is not None
        recovered.set()
        assert observed.wait(5)
    finally:
        stop.set()
        recovered.set()
        thread.join(5)
    assert not thread.is_alive()
