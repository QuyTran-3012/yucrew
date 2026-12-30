import hashlib
from unittest.mock import MagicMock

import pytest
from sqlalchemy import select

from aegisflow.db.tables import runtime_probe
from aegisflow.orchestration import worker
from aegisflow.orchestration.worker import WorkerService
from aegisflow.runtime.probe import probe_binary
from tests.api.conftest import *  # noqa: F403


def test_changed_binary_is_not_executed(tmp_path):
    marker = tmp_path / "marker"
    binary = tmp_path / "cli"
    binary.write_text(f"#!/bin/sh\ntouch {marker}\n")
    binary.chmod(0o700)
    result = probe_binary(binary, "0" * 64)
    assert result["reason"] == "binary_changed"
    assert not marker.exists()


def test_hanging_version_times_out(tmp_path):
    binary = tmp_path / "cli"
    binary.write_text("#!/bin/sh\nexec sleep 30\n")
    binary.chmod(0o700)
    digest = hashlib.sha256(binary.read_bytes()).hexdigest()
    result = probe_binary(binary, digest, timeout=0.1)
    assert result["reason"] == "version_failed"


def test_reasons_and_clean_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("SECRET_CANARY", "canary")
    binary = tmp_path / "cli"
    binary.write_text('#!/bin/sh\n[ -z "$SECRET_CANARY" ] || exit 1\necho "2.1.332 (Claude Code)"\n')
    binary.chmod(0o700)
    digest = hashlib.sha256(binary.read_bytes()).hexdigest()
    assert probe_binary(binary, digest) == {
        "path_found": True,
        "sha256": digest,
        "version": "2.1.332",
        "reason": None,
    }
    assert probe_binary(None, None)["reason"] == "not_configured"
    assert probe_binary(tmp_path / "missing", digest)["reason"] == "not_found"
    assert probe_binary(binary, None)["reason"] == "not_certified"
    binary.chmod(0o722)
    assert probe_binary(binary, digest)["reason"] == "binary_unsafe"
    silent = tmp_path / "silent"
    silent.write_text("#!/bin/sh\n")
    silent.chmod(0o700)
    digest = hashlib.sha256(silent.read_bytes()).hexdigest()
    assert probe_binary(silent, digest)["reason"] == "version_failed"


def test_worker_records_what_is_installed_every_ten_minutes(engine, db, tmp_path, monkeypatch):
    service = WorkerService(
        engine,
        MagicMock(),
        MagicMock(),
        MagicMock(),
        MagicMock(),
        "",
        claude_path=tmp_path / "missing",
        codex_path=tmp_path / "also-missing",
    )
    clock = [1000.0]
    monkeypatch.setattr(worker, "monotonic", lambda: clock[0])
    for name in ("_beat", "_repositories", "_relay", "_redeliver", "_recover", "_sweep"):
        monkeypatch.setattr(service, name, lambda: 0)
    times = []
    for step in (0, 599, 1):
        clock[0] += step
        service.tick()
        with engine.connect() as conn:
            row = conn.execute(
                select(runtime_probe).where(runtime_probe.c.profile_id == "claude-linux")
            ).one()
        times.append(row.checked_at)
    assert (row.profile_id, row.path_found, row.reason) == ("claude-linux", False, "not_found")
    assert times[0] == times[1] < times[2]
    with engine.connect() as conn:
        rows = {row.profile_id: row for row in conn.execute(select(runtime_probe)).all()}
    assert set(rows) == {"claude-linux", "codex-linux"}
    assert rows["codex-linux"].reason == "not_found"


def test_shared_cli_version_parser():
    from aegisflow.runtime.profiles import cli_version

    assert cli_version("2.1.332 (Claude Code)") == "2.1.332"
    assert cli_version("codex-cli 0.171.0") == "0.171.0"
    with pytest.raises(ValueError, match="version_invalid"):
        cli_version("version unknown")


def test_second_profile_is_recorded_when_first_probe_raises(engine, db, tmp_path, monkeypatch):
    service = WorkerService(
        engine,
        MagicMock(),
        MagicMock(),
        MagicMock(),
        MagicMock(),
        "",
        claude_path=tmp_path / "claude",
        codex_path=tmp_path / "codex",
    )
    real_probe = worker.probe_binary

    def fail_claude(path, expected, **kwargs):
        if path == tmp_path / "claude":
            raise OSError("probe failed")
        return real_probe(path, expected, **kwargs)

    monkeypatch.setattr(worker, "probe_binary", fail_claude)
    service._probe()
    with engine.connect() as conn:
        rows = {row.profile_id for row in conn.execute(select(runtime_probe)).all()}
    assert rows == {"codex-linux"}
