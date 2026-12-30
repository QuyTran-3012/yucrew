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
