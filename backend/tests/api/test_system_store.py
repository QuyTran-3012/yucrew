from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from aegisflow.db.tables import system_command
from aegisflow.ops import store


def test_status_revision(db):
    now = datetime.now(UTC)
    with db.begin():
        assert store.write_status(db, {"state": "running", "cpuPercent": 1}, now) == 1
        assert store.write_status(db, {"state": "running", "cpuPercent": 2}, now) == 1
        assert store.write_status(db, {"state": "stopped", "cpuPercent": 2}, now) == 2


def test_command_lifecycle_and_unique(db):
    now = datetime.now(UTC)
    with db.begin():
        store.ask(db, "one", "restart", "worker", "wait", {}, "key1", "owner", now)
    with pytest.raises(IntegrityError), db.begin():
        store.ask(db, "two", "stop", "worker", "now", {}, "key2", "owner", now)
    with db.begin():
        assert store.take_oldest(db, now, 0)["id"] == "one"
        store.finish(db, "one", "done", None, {}, now)
        assert db.execute(select(system_command.c.state)).scalar_one() == "done"


def test_expiry_wait_crash_and_retention(db):
    now = datetime.now(UTC)
    with db.begin():
        store.ask(db, "old", "check", None, None, {}, "a", "owner", now - timedelta(seconds=61))
        store.ask(db, "wait", "restart", "worker", "wait", {}, "b", "owner", now - timedelta(hours=1))
        assert store.take_oldest(db, now, 1) is None
        assert store.take_oldest(db, now, 1) is None
        assert store.take_oldest(db, now, 0)["id"] == "wait"
        store.fail_interrupted(db, now)
        assert (
            db.execute(select(system_command.c.state).where(system_command.c.id == "wait")).scalar_one()
            == "failed"
        )
        assert (
            db.execute(select(system_command.c.state).where(system_command.c.id == "old")).scalar_one()
            == "expired"
        )
        store.ask(db, "log", "logs", "api", None, {}, "c", "owner", now)
        db.execute(
            update(system_command)
            .where(system_command.c.id == "log")
            .values(state="done", ended_at=now - timedelta(hours=2))
        )
        store.delete_old(db, now)
        assert db.execute(select(system_command.c.id).where(system_command.c.id == "log")).first() is None


def test_two_takers(engine, db):
    now = datetime.now(UTC)
    with db.begin():
        store.ask(db, "single", "check", None, None, {}, "d", "owner", now)

    def take():
        with engine.begin() as conn:
            row = store.take_oldest(conn, now, 0)
            return row["id"] if row else None

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: take(), range(2)), key=lambda x: x or "") == [None, "single"]


def test_wait_six_hour_limit_and_history_retention(db):
    now = datetime.now(UTC)
    with db.begin():
        store.ask(db, "late", "stop", "worker", "wait", {}, "e", "owner", now - timedelta(hours=6, seconds=1))
        assert store.take_oldest(db, now, 1) is None
        assert (
            db.execute(select(system_command.c.state).where(system_command.c.id == "late")).scalar_one()
            == "expired"
        )
        store.ask(db, "history", "check", None, None, {}, "f", "owner", now)
        db.execute(
            update(system_command)
            .where(system_command.c.id == "history")
            .values(state="done", ended_at=now - timedelta(days=89))
        )
        store.delete_old(db, now)
        assert (
            db.execute(select(system_command.c.id).where(system_command.c.id == "history")).scalar_one()
            == "history"
        )
        db.execute(
            update(system_command)
            .where(system_command.c.id == "history")
            .values(ended_at=now - timedelta(days=91))
        )
        store.delete_old(db, now)
        assert db.execute(select(system_command.c.id).where(system_command.c.id == "history")).first() is None
