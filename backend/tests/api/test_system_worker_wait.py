from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Event
from unittest.mock import MagicMock

import pytest
from sqlalchemy import update

from aegisflow.db.tables import system_command
from aegisflow.ops import store
from aegisflow.ops.loop import Loop
from aegisflow.orchestration.worker import system_claim_gate


def test_worker_wait_blocks_only_open_wait_commands(db):
    with db.begin():
        assert not store.worker_waiting(db)


@pytest.mark.parametrize("final", ["done", "failed", "expired"])
def test_claim_gate_resumes_after_final_state(engine, db, final):
    now = datetime.now(UTC)
    with db.begin():
        store.ask(db, "wait", "restart", "worker", "wait", {}, "key", "owner", now)
    entered = Event()

    def claim():
        with system_claim_gate(engine):
            entered.set()

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(claim)
        assert not entered.wait(0.2)
        with engine.begin() as conn:
            conn.execute(update(system_command).where(system_command.c.id == "wait").values(state=final))
        assert entered.wait(3)
        future.result(timeout=3)


def test_claim_gate_fences_ops_after_check(engine, db):
    now = datetime.now(UTC)
    with system_claim_gate(engine):
        with engine.begin() as conn:
            store.ask(conn, "race", "restart", "worker", "wait", {}, "key", "owner", now)
        with ThreadPoolExecutor(max_workers=1) as pool:

            def take():
                with engine.begin() as conn:
                    return store.try_worker_lock(conn)

            assert not pool.submit(take).result(timeout=3)
    with engine.begin() as conn:
        assert store.try_worker_lock(conn)
        store.take_oldest(conn, now, 0)
        store.finish(conn, "race", "done", None, None, now)
    with db.begin():
        store.ask(db, "now", "restart", "worker", "now", {}, "now-key", "owner", now)
        assert not store.worker_waiting(db)
        store.take_oldest(db, now, 0)
        store.finish(db, "now", "done", None, None, now)
        store.ask(db, "wait", "restart", "worker", "wait", {}, "wait-key", "owner", now)
        assert store.worker_waiting(db)
        store.take_oldest(db, now, 0)
        assert store.worker_waiting(db)
        store.finish(db, "wait", "done", None, None, now)
        assert not store.worker_waiting(db)


def test_ops_does_not_take_worker_command_during_claim(engine, db):
    now = datetime.now(UTC)
    manager = MagicMock()
    manager.status.return_value = {"services": []}
    loop = Loop(engine, manager, lambda: now)
    loop.started = True
    loop.status_at = now
    loop.deleted_at = now
    with system_claim_gate(engine):
        with db.begin():
            store.ask(db, "race", "restart", "worker", "wait", {}, "key", "owner", now)
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(loop.tick).result(timeout=3)
        manager.service_action.assert_not_called()
    loop.tick()
    manager.service_action.assert_called_once_with("worker", "restart")


def test_claim_gate_exits_on_stop_without_claim(engine, db):
    from threading import Thread

    with db.begin():
        store.ask(db, "stop-gate", "restart", "worker", "wait", {}, "stop-key", "owner", datetime.now(UTC))
    stopping = Event()
    finished = Event()

    def run():
        with system_claim_gate(engine, stopping.is_set) as allowed:
            assert not allowed
        finished.set()

    thread = Thread(target=run, daemon=True)
    thread.start()
    stopping.set()
    assert finished.wait(2)
    thread.join()
