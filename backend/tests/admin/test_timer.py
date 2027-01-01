from datetime import datetime

from aegisflow.admin.timer import run_due


def test_missed_jobs_run_once_and_persist(tmp_path):
    calls = []
    now = datetime.fromisoformat("2026-12-29T05:00:00+00:00")
    run_due(tmp_path, now, lambda job: calls.append(job) or True)
    run_due(tmp_path, now, lambda job: calls.append(job) or True)
    assert calls == ["backup", "retention"]
    run_due(
        tmp_path, datetime.fromisoformat("2027-01-02T05:00:00+00:00"), lambda job: calls.append(job) or True
    )
    assert calls == ["backup", "retention", "backup", "retention"]


def test_failure_is_not_retried_until_next_day(tmp_path):
    calls = []

    def fail(job):
        calls.append(job)
        return False

    now = datetime.fromisoformat("2026-12-29T05:00:00+00:00")
    run_due(tmp_path, now, fail)
    run_due(tmp_path, now, fail)
    assert calls == ["backup", "retention"]
    run_due(tmp_path, datetime.fromisoformat("2026-12-30T05:00:00+00:00"), fail)
    assert calls == ["backup", "retention", "backup", "retention"]


def test_each_job_runs_at_its_own_scheduled_time(tmp_path):
    calls = []

    def run(job):
        calls.append(job)
        return True

    run_due(tmp_path, datetime.fromisoformat("2026-12-29T03:14:00+00:00"), run)
    assert calls == ["backup", "retention"]
    run_due(tmp_path, datetime.fromisoformat("2026-12-29T03:15:00+00:00"), run)
    assert calls == ["backup", "retention", "backup"]
    run_due(tmp_path, datetime.fromisoformat("2026-12-29T04:15:00+00:00"), run)
    assert calls == ["backup", "retention", "backup", "retention"]


def test_schedule_survives_one_job_exception(tmp_path):
    calls = []

    def run(job):
        calls.append(job)
        if job == "backup":
            raise OSError("unavailable")
        return True

    run_due(tmp_path, datetime.fromisoformat("2026-12-29T05:00:00+00:00"), run)
    assert calls == ["backup", "retention"]


def test_timer_polls_commands_within_five_seconds():
    from aegisflow.admin import timer

    assert timer._POLL_INTERVAL_SECONDS <= 5


def test_backup_unknown_estimate_is_attempted_but_known_full_disk_is_refused(monkeypatch, tmp_path):
    from subprocess import CompletedProcess

    from aegisflow.admin import backup_jobs

    calls = []
    monkeypatch.setattr(
        backup_jobs.subprocess,
        "run",
        lambda args, **kwargs: calls.append(args) or CompletedProcess(args, 0),
    )
    code, output = backup_jobs.run_backup(tmp_path, None, 0)
    assert code is None
    assert output == {"copied": "database_dump_and_unique_referenced_blobs", "bundle": None}
    assert len(calls) == 1
    code, output = backup_jobs.run_backup(tmp_path, 101, 100)
    assert (code, output) == ("backup_no_space", {"estimateBytes": 101, "freeBytes": 100})
    assert len(calls) == 1


def test_successful_backup_keeps_cli_bundle_path(monkeypatch, tmp_path):
    from subprocess import CompletedProcess

    from aegisflow.admin import backup_jobs

    bundle = tmp_path / "backups" / "chosen-bundle"
    calls = []
    checks = []
    monkeypatch.setattr(
        backup_jobs.subprocess,
        "run",
        lambda args, **kwargs: calls.append(kwargs) or CompletedProcess(args, 0, stdout=f"{bundle}\n"),
    )
    monkeypatch.setattr(backup_jobs, "verify_backup", lambda path: checks.append(path))

    code, output = backup_jobs.run_backup(tmp_path, None, 0)

    assert code is None
    assert output == {
        "copied": "database_dump_and_unique_referenced_blobs",
        "bundle": bundle.name,
    }
    assert calls[0]["stdout"] is backup_jobs.subprocess.PIPE
    assert checks == []


def test_successful_backup_marks_only_the_bundle_named_by_cli(monkeypatch):
    from datetime import UTC, datetime

    from aegisflow.admin.backup_jobs import record_backup_success

    entries = [
        {
            "name": "older",
            "result": "failed",
            "checkedAt": "2026-12-30T03:00:00+00:00",
            "reason": "backup_check_failed",
        },
        {"name": "chosen-bundle", "result": "unchecked", "checkedAt": None, "reason": None},
    ]
    now = datetime(2027, 1, 1, 3, 0, tzinfo=UTC)

    record_backup_success(entries, {"bundle": "/backups/chosen-bundle"}, now)

    assert entries[0] == {
        "name": "older",
        "result": "failed",
        "checkedAt": "2026-12-30T03:00:00+00:00",
        "reason": "backup_check_failed",
    }
    assert entries[1] == {
        "name": "chosen-bundle",
        "result": "ok",
        "checkedAt": "2027-01-01T03:00:00+00:00",
        "reason": None,
    }


def test_manifest_refresh_does_not_check_bundle_and_keeps_check_result(
    settings, engine, db, tmp_path, monkeypatch
):
    from datetime import UTC, datetime
    from importlib.metadata import version

    from aegisflow.admin import backup_jobs
    from aegisflow.admin.backup import create_backup, verify_backup

    bundle = create_backup(settings, tmp_path / "backups")
    checked_at = "2026-12-30T03:00:00+00:00"
    previous = [
        {
            "name": bundle.name,
            "result": "failed",
            "checkedAt": checked_at,
            "reason": "backup_check_failed",
        }
    ]

    checks = []

    def counted_check(path):
        checks.append(path)
        return verify_backup(path)

    monkeypatch.setattr(backup_jobs, "verify_backup", counted_check)
    entries = backup_jobs.read_backup_index(bundle.parent, previous)
    assert checks == []
    assert entries[0]["result"] == "failed"
    assert entries[0]["checkedAt"] == checked_at
    assert entries[0]["reason"] == "backup_check_failed"
    assert entries[0]["productVersion"] == version("aegisflow")
    code, checked = backup_jobs.checked_inventory(bundle.parent, entries, datetime.now(UTC))
    assert code is None
    assert checks == [bundle]
    assert checked[0]["result"] == "ok"
    assert checked[0]["checkedAt"]
    (bundle / "database.dump").write_bytes(b"damaged")
    code, checked_again = backup_jobs.checked_inventory(bundle.parent, checked, datetime.now(UTC))
    assert code == "backup_check_failed"
    assert checked_again[0]["result"] == "failed"
    assert checked_again[0]["reason"] == "backup_check_failed"
