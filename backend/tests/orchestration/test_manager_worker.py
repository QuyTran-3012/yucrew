"""Manager có luồng riêng và dừng cùng worker."""

import asyncio
from threading import Event, current_thread
from unittest.mock import MagicMock

from aegisflow.manager.cycle import CaseCycle
from aegisflow.orchestration import worker


def test_manager_thread_is_independent_and_stops(monkeypatch, caplog):
    entered, released, stopped = Event(), Event(), Event()
    names = []

    class Cycle(CaseCycle):
        def __init__(self):
            pass

        def run(self, stop=lambda: False):
            names.append(current_thread().name)
            if len(names) == 1:
                raise RuntimeError("private-" + "answer")
            entered.set()
            while not stop():
                released.wait(0.005)
            stopped.set()
            return False

    service = worker.WorkerService(
        MagicMock(), MagicMock(), MagicMock(), MagicMock(), MagicMock(), "", manager_cycle=Cycle()
    )
    ticks = []
    monkeypatch.setattr(worker.signal, "signal", lambda *_: None)
    monkeypatch.setattr(service, "tick", lambda: ticks.append(current_thread().name) or 0)

    def run(coroutine):
        coroutine.close()
        assert entered.wait(4)
        assert ticks and names[-1] not in ticks

    monkeypatch.setattr(asyncio, "run", run)
    try:
        service.run(False)
        assert stopped.is_set()
        assert "private-answer" not in caplog.text
    finally:
        released.set()
