from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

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


def test_manager_and_timer_status_writes_preserve_each_other(db):
    from aegisflow.db.tables import system_status

    now = datetime.now(UTC)
    manager = {"services": [{"id": "api", "state": "running"}], "tools": [], "install": {"kind": "host"}}
    with db.begin():
        store.write_status(db, manager, now)
        store.write_backup_status(
            db,
            {
                "backups": [
                    {"name": "bundle-a", "result": "ok", "sizeBytes": 12, "checkedAt": now.isoformat()}
                ],
                "freeBytes": 800,
                "estimateBytes": 300,
                "seenAt": now.isoformat(),
                "busy": False,
            },
            now,
        )
    before = db.execute(select(system_status)).mappings().one()
    db.commit()
    with db.begin():
        store.write_status(
            db, {**manager, "services": [{"id": "api", "state": "stopped"}]}, now + timedelta(seconds=5)
        )
    after_manager = db.execute(select(system_status)).mappings().one()
    db.commit()
    assert after_manager["report"]["backup"] == before["report"]["backup"]
    with db.begin():
        store.write_backup_status(
            db,
            {
                "backups": [
                    {
                        "name": "bundle-a",
                        "result": "ok",
                        "sizeBytes": 24,
                        "checkedAt": (now + timedelta(seconds=8)).isoformat(),
                    }
                ],
                "freeBytes": 700,
                "estimateBytes": 300,
                "seenAt": (now + timedelta(seconds=8)).isoformat(),
                "busy": True,
            },
            now + timedelta(seconds=8),
        )
    after_timer = db.execute(select(system_status)).mappings().one()
    db.commit()
    assert after_timer["checked_at"] == after_manager["checked_at"]
    assert after_timer["report"]["services"] == after_manager["report"]["services"]
    assert after_timer["revision"] == after_manager["revision"]
    with db.begin():
        store.write_backup_status(
            db,
            {
                "backups": [
                    {"name": "bundle-a", "result": "ok"},
                    {"name": "bundle-b", "result": "unchecked"},
                ],
                "freeBytes": 700,
                "estimateBytes": 300,
                "seenAt": now.isoformat(),
                "busy": False,
            },
            now + timedelta(seconds=9),
        )
    assert db.execute(select(system_status.c.revision)).scalar_one() == after_manager["revision"] + 1


def test_manager_interruption_does_not_close_timer_backup_commands(db):
    now = datetime.now(UTC)
    with db.begin():
        store.ask(db, "manager", "restart", "worker", "now", {}, "m", "owner", now)
        store.ask(db, "backup", "backup", None, None, {}, "b", "owner", now)
        store.ask(db, "backup-check", "backup_check", None, None, {}, "c", "owner", now)
        store.take_oldest(db, now, 0)
        db.execute(
            update(system_command)
            .where(system_command.c.id.in_(("backup", "backup-check")))
            .values(state="running", started_at=now)
        )
        store.fail_interrupted(db, now)
    rows = db.execute(select(system_command.c.id, system_command.c.state)).all()
    assert dict(rows) == {"manager": "failed", "backup": "running", "backup-check": "running"}


def test_real_loop_and_timer_status_writes_keep_both_reports(engine):
    from sqlalchemy import select

    from aegisflow.admin.backup_jobs import write_backup_report
    from aegisflow.db.tables import system_status
    from aegisflow.ops.loop import Loop

    manager = MagicMock()
    manager.status.return_value = {"services": [{"id": "api", "state": "running"}]}
    at = datetime(2026, 12, 31, tzinfo=UTC)
    loop = Loop(engine, manager, lambda: at)
    assert loop._status(at)
    write_backup_report(engine, [{"name": "bundle", "result": "unchecked"}], 900, 400, at)
    manager.status.return_value = {"services": [{"id": "api", "state": "stopped"}]}
    assert loop._status(at + timedelta(seconds=10))
    with engine.connect() as conn:
        row = conn.execute(select(system_status)).mappings().one()
    assert row["report"]["services"][0]["state"] == "stopped"
    assert row["report"]["backup"]["backups"][0]["name"] == "bundle"
    assert row["report"]["backup"]["busy"] is False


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


def test_backup_commands_are_reserved_for_timer(db):
    now = datetime.now(UTC)
    with db.begin():
        store.ask(db, "backup", "backup", None, None, {}, "backup-key", "owner", now)
        assert store.take_oldest(db, now, 0) is None
        command = store.take_timer_command(db, now)
        assert command["id"] == "backup"
        assert command["state"] == "running"
        assert store.take_timer_command(db, now) is None


def test_backup_commands_are_serialized_and_crash_closed(db):
    now = datetime.now(UTC)
    with db.begin():
        store.ask(db, "backup", "backup", None, None, {}, "backup-key", "owner", now)
        store.ask(db, "check", "backup_check", None, None, {}, "check-key", "owner", now)
        first = store.take_timer_command(db, now)
        assert first is not None
        assert store.take_timer_command(db, now) is None
        store.fail_interrupted_timer(db, now)
        assert (
            db.execute(select(system_command.c.code).where(system_command.c.id == "backup")).scalar_one()
            == "timer_interrupted"
        )
        assert store.take_timer_command(db, now)["id"] == "check"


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
