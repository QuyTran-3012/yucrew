from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier
from unittest.mock import Mock

import pytest
from sqlalchemy import insert, select, update

from aegisflow.db.tables import attempt as attempt_table
from aegisflow.db.tables import runtime_account, runtime_attempt, runtime_profile, service_state
from aegisflow.runtime.gates import (
    account_lock,
    close_attempt,
    may_spawn,
    open_attempt,
    record_ack,
    record_container,
)
from aegisflow.runtime.profiles import BinaryIdentity
from aegisflow.settings import Settings
from tests.api.conftest import *  # noqa: F403
from tests.orchestration.conftest import run_seed  # noqa: F401


def test_missing_key_blocks_before_database_access(tmp_path):
    conn = Mock()
    conn.scalar.return_value = False
    settings = Settings(database_url="postgresql://unused", data_dir=tmp_path)
    binary = BinaryIdentity(path="fake", sha256="a" * 64, version="2.1.319")
    assert may_spawn(conn, settings, "profile", "account", binary) == "config_key_missing"
    assert conn.scalar.call_count == 1


def test_account_lock_returns_database_result():
    conn = Mock()
    conn.scalar.return_value = False
    assert account_lock(conn, "account") is False


def test_account_lock_serializes_transactions_and_releases_after_commit(engine):
    barrier = Barrier(2, timeout=5)

    def contender():
        with engine.begin() as conn:
            barrier.wait()
            acquired = account_lock(conn, "account")
            barrier.wait()
            return acquired

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: contender(), range(2)))
    assert sorted(results) == [False, True]
    with engine.begin() as conn:
        assert account_lock(conn, "account")


def test_may_spawn_checks_reasons_in_order(engine, db, tmp_path):
    key = tmp_path / "key"
    key.write_text("fake")
    settings = Settings(database_url="postgresql://unused", data_dir=tmp_path, key_file=key)
    binary = BinaryIdentity(path="fake", sha256="a" * 64, version="2.1.319")
    with engine.begin() as conn:
        conn.execute(insert(service_state).values(singleton=True, paused=True))
        assert may_spawn(conn, settings, "p", "a", binary) == "service_paused"
        conn.execute(update(service_state).values(paused=False))
        assert may_spawn(conn, settings, "p", "a", binary) == "profile_unknown"
        conn.execute(
            insert(runtime_profile).values(
                id="p", cli="claude", cli_version="2.1.319", os="linux", backend="x", binary_sha256="a" * 64
            )
        )
        assert may_spawn(conn, settings, "p", "a", binary) == "profile_not_certified"
        conn.execute(
            update(runtime_profile).values(
                status="certified", report={}, report_digest="d", certified_at=datetime.now(UTC)
            )
        )
        assert may_spawn(conn, settings, "p", "a", binary) == "profile_not_enabled"
        conn.execute(update(runtime_profile).values(status="disabled"))
        assert may_spawn(conn, settings, "p", "a", binary) == "profile_disabled"
        conn.execute(
            update(runtime_profile).values(status="enabled", binary_sha256="b" * 64, cli_version="2.1.332")
        )
        assert may_spawn(conn, settings, "p", "a", binary) == "binary_changed"
        conn.execute(update(runtime_profile).values(binary_sha256="a" * 64))
        assert may_spawn(conn, settings, "p", "a", binary) == "version_changed"
        conn.execute(update(runtime_profile).values(cli_version="99.0.0"))
        unknown = BinaryIdentity(path="fake", sha256="a" * 64, version="99.0.0")
        assert may_spawn(conn, settings, "p", "a", unknown) == "cli_version_unknown"
        conn.execute(update(runtime_profile).values(cli_version="2.1.319"))
        assert may_spawn(conn, settings, "p", "a", binary) == "account_missing"
        conn.execute(
            insert(runtime_account).values(
                id="a", provider="fake", label="fake", status="revoked", revoked_at=datetime.now(UTC)
            )
        )
        assert may_spawn(conn, settings, "p", "a", binary) == "account_revoked"
        conn.execute(update(runtime_account).values(status="active"))
        assert may_spawn(conn, settings, "p", "a", binary) is None

        def broken_observer(profile):
            raise ValueError("invalid certificate")

        assert may_spawn(conn, settings, "p", "a", binary, profile_observer=broken_observer) is None


def test_attempt_ack_and_extinction(engine, db, run_seed):  # noqa: F811
    project, request, stage = run_seed()
    with engine.begin() as conn:
        conn.execute(
            insert(attempt_table).values(
                project_id=project,
                id="a",
                request_id=request,
                stage_run_id=stage,
                generation=0,
                policy_epoch=0,
            )
        )
        conn.execute(
            insert(runtime_profile).values(
                id="p", cli="x", cli_version="1", os="linux", backend="x", binary_sha256="a" * 64
            )
        )
        open_attempt(conn, project, "a", "p", None, None, "container")
        record_ack(conn, project, "a", 5)
        record_ack(conn, project, "a", 3)
        close_attempt(conn, project, "a", "unknown", None)
        row = conn.execute(select(runtime_attempt)).mappings().one()
        assert row["ack_seq"] == 5
        assert row["extinction"] == "unknown"
        assert row["closed_at"] is None
        close_attempt(conn, project, "a", "confirmed", 0)
        assert conn.scalar(select(runtime_attempt.c.closed_at)) is not None
        record_container(conn, project, "a", "late-container", datetime.now(UTC))
        close_attempt(conn, project, "a", "unknown", 9)
        unchanged = conn.execute(select(runtime_attempt)).mappings().one()
        assert unchanged["extinction"] == "confirmed"
        assert unchanged["exit_code"] == 0
        assert unchanged["container_id"] is None


def test_missing_updates_raise_lookup_error(engine, db, run_seed):  # noqa: F811
    project, _, _ = run_seed()
    with engine.begin() as conn:
        with pytest.raises(LookupError):
            record_ack(conn, project, "missing", 1)
        with pytest.raises(LookupError):
            record_container(conn, project, "missing", "container", datetime.now(UTC))
        with pytest.raises(LookupError):
            close_attempt(conn, project, "missing", "confirmed", 0)


def test_may_spawn_rejects_account_from_other_provider(engine, db, tmp_path):
    key = tmp_path / "key"
    key.write_text("fake")
    settings = Settings(database_url="postgresql://unused", data_dir=tmp_path, key_file=key)
    with engine.begin() as conn:
        for profile_id, cli in (("claude-linux", "claude"), ("codex-linux", "codex")):
            conn.execute(
                insert(runtime_profile).values(
                    id=profile_id,
                    cli=cli,
                    cli_version="2.1.319" if cli == "claude" else "0.171.0",
                    os="linux",
                    backend="docker",
                    binary_sha256="a" * 64,
                    status="enabled",
                    report={},
                    report_digest="d",
                    certified_at=datetime.now(UTC),
                )
            )
        conn.execute(
            insert(runtime_account).values(
                id="anthropic-account", provider="anthropic", label="a", status="active"
            )
        )
        conn.execute(
            insert(runtime_account).values(id="openai-account", provider="openai", label="b", status="active")
        )
        claude = BinaryIdentity(path="fake", sha256="a" * 64, version="2.1.319")
        codex = BinaryIdentity(path="fake", sha256="a" * 64, version="0.171.0")
        assert may_spawn(conn, settings, "claude-linux", "openai-account", claude) == "account_wrong_provider"
        assert (
            may_spawn(conn, settings, "codex-linux", "anthropic-account", codex) == "account_wrong_provider"
        )
        assert may_spawn(conn, settings, "claude-linux", "anthropic-account", claude) is None
        assert may_spawn(conn, settings, "codex-linux", "openai-account", codex) is None
