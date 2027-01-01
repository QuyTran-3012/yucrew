"""Kiểm adapter Compose giữ nguyên quy tắc mount của S1."""

import importlib.util
import json
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("home_admin", ROOT / "deploy/images/home-admin.py")
assert spec is not None and spec.loader is not None
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)


def test_override_calls_s1_and_only_mounts_worker_preview(tmp_path, monkeypatch, capsys):
    (tmp_path / "config").write_text("YUCREW_EXECUTION=simulated\n")
    seen = []

    def launch(values, image, install):
        seen.append(values)
        return (
            "docker",
            "--mount",
            f"type=bind,src={tmp_path}/data,dst={tmp_path}/data",
            "--mount",
            "type=bind,src=/tool,dst=/tool,readonly",
        )

    monkeypatch.setattr(helper, "launch_arguments", launch)
    helper.override(tmp_path)
    actual = json.loads(capsys.readouterr().out)
    assert set(actual["services"]) == {"worker", "preview"}
    for service in actual["services"].values():
        assert service["volumes"] == [dict(type="bind", source="/tool", target="/tool", read_only=True)]
    assert seen[0]["YUCREW_DATA_DIR"] == str(tmp_path / "data")


def test_reset_rejects_arbitrary_home_before_database_access(tmp_path, monkeypatch):
    monkeypatch.setenv("YUCREW_DATA_DIR", "/different/data")
    monkeypatch.setattr(helper, "create_engine", lambda *a, **k: pytest.fail("database accessed"))
    with pytest.raises(ValueError, match="restore_target_invalid"):
        helper.reset(tmp_path, "manual")


def test_admin_reads_database_secret_in_container_only(tmp_path, monkeypatch):
    value = "test-" + os.urandom(16).hex()
    secret = tmp_path / "secret"
    secret.write_text(value)
    monkeypatch.setenv("YUCREW_DATABASE_URL_FILE", str(secret))
    monkeypatch.delenv("YUCREW_DATABASE_URL", raising=False)
    monkeypatch.delenv("YUCREW_RESTORE_DATABASE_URL", raising=False)
    helper.environment()
    assert os.environ["YUCREW_DATABASE_URL"] == value
    assert os.environ["YUCREW_RESTORE_DATABASE_URL"] == value


def test_certify_deletes_previous_report_before_environment_can_fail(tmp_path, monkeypatch):
    target = tmp_path / "data" / "certification" / "claude"
    target.mkdir(parents=True)
    report = target / "report.json"
    report.write_text("previous report")
    monkeypatch.setattr(helper.sys, "argv", ["home-admin.py", "--certify", str(tmp_path), "claude"])
    monkeypatch.delenv("YUCREW_DATABASE_URL_FILE", raising=False)
    with pytest.raises(KeyError, match="YUCREW_DATABASE_URL_FILE"):
        helper.main()
    assert not report.exists()


@pytest.mark.parametrize("conformance_result", [0, 1])
def test_certify_script_path_sweeps_real_cli_objects_without_replacing_result(
    tmp_path, monkeypatch, conformance_result
):
    from subprocess import CompletedProcess

    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config").write_text("YUCREW_CLAUDE_PATH=/usr/bin/claude\n")
    calls = []

    class StrictDocker:
        def __init__(self, install):
            assert install.startswith("p-certify-")

        def run(self, *args, **kwargs):
            calls.append(args)
            if args[:2] == ("volume", "ls") and "--no-trunc" in args:
                raise AssertionError("unsupported volume ls flag")
            if args[0] == "ps":
                raise RuntimeError("cleanup failed")
            return CompletedProcess(args, 0, b"", b"")

    monkeypatch.setattr(helper, "environment", lambda: None)
    monkeypatch.setattr(helper, "read_configuration", lambda _: {"YUCREW_CLAUDE_PATH": "/usr/bin/claude"})
    monkeypatch.setattr("aegisflow.runtime.docker.Docker", StrictDocker)
    monkeypatch.setenv("YUCREW_CONFORMANCE_INSTALL", "p-certify-012345abcdef")
    monkeypatch.setattr(helper.sys, "argv", ["home-admin.py", "--certify", str(tmp_path), "claude"])
    from aegisflow.runtime import conformance

    monkeypatch.setattr(conformance, "main", lambda: conformance_result)
    assert helper.main() == conformance_result
    assert any(call[:3] == ("volume", "ls", "-q") for call in calls)


def test_pause_is_idempotent_and_preserves_existing_pause(engine, db, monkeypatch, capsys):
    from sqlalchemy import select, update

    from aegisflow.db.tables import service_state

    monkeypatch.setenv("YUCREW_DATABASE_URL", engine.url.render_as_string(hide_password=False))
    with engine.begin() as connection:
        connection.execute(update(service_state).values(paused=False, pause_reason=None))
    helper.pause()
    assert capsys.readouterr().out.strip() == "resume"
    helper.pause()
    assert capsys.readouterr().out.strip() == "resume"
    with engine.begin() as connection:
        connection.execute(update(service_state).values(paused=True, pause_reason="restored"))
    helper.pause()
    assert capsys.readouterr().out.strip() == "paused"
    with engine.connect() as connection:
        assert connection.execute(select(service_state.c.pause_reason)).scalar_one() == "restored"
