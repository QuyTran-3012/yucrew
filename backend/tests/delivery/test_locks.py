from collections.abc import Callable
from hashlib import sha256

import pytest
from sqlalchemy import Engine, text

from aegisflow.delivery.locks import repository_lock


class DelayedDropConnection:
    def __init__(self, connection) -> None:
        self.connection = connection
        self.statements: list[str] = []

    def scalar(self, statement, parameters=None):
        self.statements.append(str(statement))
        return self.connection.scalar(statement, parameters)

    def execution_options(self, **options):
        self.connection.execution_options(**options)
        return self

    def invalidate(self) -> None:
        pass

    def close(self) -> None:
        pass


def test_repository_lock_unlocks_before_a_delayed_drop(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = engine.connect()
    delayed = DelayedDropConnection(first)
    connect: Callable = engine.connect
    calls = 0

    def connect_once():
        nonlocal calls
        calls += 1
        return delayed if calls == 1 else connect()

    monkeypatch.setattr(engine, "connect", connect_once)
    try:
        with pytest.raises(RuntimeError, match="body_failure"):
            with repository_lock(engine, "delayed-drop") as acquired:
                assert acquired
                raise RuntimeError("body_failure")

        with repository_lock(engine, "delayed-drop") as acquired:
            assert acquired
    finally:
        first.close()


def test_repository_lock_does_not_hide_body_failure_when_backend_is_killed(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = engine.connect()
    delayed = DelayedDropConnection(first)
    connect: Callable = engine.connect
    calls = 0

    def connect_once():
        nonlocal calls
        calls += 1
        return delayed if calls == 1 else connect()

    try:
        monkeypatch.setattr(engine, "connect", connect_once)
        with pytest.raises(RuntimeError, match="body_failure"):
            with repository_lock(engine, "killed-backend") as acquired:
                assert acquired
                pid = delayed.scalar(text("SELECT pg_backend_pid()"))
                with connect() as killer:
                    killer.execute(text("SELECT pg_terminate_backend(:pid)"), {"pid": pid})
                    killer.commit()
                raise RuntimeError("body_failure")
    finally:
        first.close()

    with repository_lock(engine, "killed-backend") as acquired:
        assert acquired


def test_repository_lock_does_not_unlock_when_not_acquired(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = int.from_bytes(sha256(b"held").digest()[:8], "big", signed=True)
    with engine.connect() as holder:
        holder.execute(text("SELECT pg_advisory_lock(:key)"), {"key": key})
        holder.commit()

        connection = engine.connect()
        calls: list[str] = []
        original_scalar = connection.scalar

        def scalar(statement, parameters=None):
            calls.append(str(statement))
            return original_scalar(statement, parameters)

        monkeypatch.setattr(connection, "scalar", scalar)
        monkeypatch.setattr(engine, "connect", lambda: connection)
        try:
            with repository_lock(engine, "held") as acquired:
                assert not acquired
            assert len(calls) == 1
            assert "pg_try_advisory_lock" in calls[0]
        finally:
            connection.close()
