import os
import signal
import subprocess
import sys
import threading
import time

import pytest
from sqlalchemy import select

from aegisflow.db import tables as t
from tests.orchestration.conftest import REGISTRY

STAGE = REGISTRY.workflows["small-change"].planning[0]


@pytest.fixture
def scenario(client, signed_in, member_project, bind_repository, engine, database_url, tmp_path):
    processes = []

    def submit(number):
        project = member_project(f"process-{number}")
        bind_repository(project)
        response = client.post(
            f"/api/v1/projects/{project}/requests",
            json={
                "title": f"Process {number}",
                "workflow": "small-change",
                "touchesUi": False,
                "draft": False,
            },
            headers=signed_in | {"Idempotency-Key": f"process-{number}"},
        )
        assert response.status_code == 201
        return project

    def start(**extra):
        env = (
            os.environ
            | {
                "YUCREW_DATABASE_URL": database_url,
                "YUCREW_DATA_DIR": str(tmp_path / "artifacts"),
                "PROCESS_DIR": str(tmp_path),
                "LEASE_TTL": "2",
                "HEARTBEAT": "1",
                "BACKOFF": "1",
            }
            | extra
        )
        proc = subprocess.Popen([sys.executable, "-m", "tests.orchestration.slow_worker", "--loop"], env=env)
        processes.append(proc)
        return proc

    def wait(predicate, timeout=25):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            threading.Event().wait(0.05)
        raise AssertionError("condition timed out")

    def gate(project):
        with engine.connect() as conn:
            return (
                conn.scalar(select(t.request.c.status).where(t.request.c.project_id == project))
                == "waiting_approval"
            )

    def rows(table, project):
        with engine.connect() as conn:
            return conn.execute(select(table).where(table.c.project_id == project)).all()

    yield submit, start, wait, gate, rows, tmp_path
    for proc in processes:
        if proc.poll() is None:
            proc.send_signal(signal.SIGCONT)
            proc.kill()
        proc.wait(timeout=10)


def check_chain(rows, project):
    runs = rows(t.stage_run, project)
    attempts = rows(t.attempt, project)
    assert [r.stage_id for r in sorted(runs, key=lambda r: r.step_index)] == list(
        REGISTRY.workflows["small-change"].planning
    )
    for run in runs:
        accepted = [a for a in attempts if a.stage_run_id == run.id and a.ended_at and a.error_kind is None]
        if run.status == "waiting_approval":
            assert not [a for a in attempts if a.stage_run_id == run.id]
        else:
            assert len(accepted) == 1
    return runs, attempts


def test_killed_adapter_is_recovered(scenario):
    submit, start, wait, gate, rows, path = scenario
    project = submit("kill")
    first = start(SLOW_STAGE=STAGE)
    wait(lambda: bool(list(path.glob(f"{STAGE}-1-*"))))
    first.kill()
    first.wait(timeout=10)
    start()
    wait(lambda: gate(project))
    runs, attempts = check_chain(rows, project)
    assert any(a.generation == 1 and a.error_kind == "crash" for a in attempts)
    assert any(a.generation == 2 and a.error_kind is None and a.ended_at for a in attempts)
    grants = rows(t.retry_grant, project)
    crashed = next(a for a in attempts if a.generation == 1 and a.error_kind == "crash")
    assert len(grants) == 1
    assert grants[0].cause == "temporary"
    assert grants[0].stage_run_id == crashed.stage_run_id
    assert grants[0].ordinal == 1


def test_killed_after_accept_does_not_repeat_stage(scenario):
    submit, start, wait, gate, rows, path = scenario
    project = submit("accept")
    first = start(PAUSE_ACCEPT=STAGE)
    wait(lambda: (path / "accepted").exists())
    first.kill()
    first.wait(timeout=10)
    start()
    wait(lambda: gate(project))
    check_chain(rows, project)
    assert len([line for line in (path / "calls").read_text().splitlines() if line.split()[0] == STAGE]) == 1


def test_stopped_worker_rejects_late_output_and_keeps_serving(scenario):
    submit, start, wait, gate, rows, path = scenario
    project = submit("stopped")
    first = start(SLOW_STAGE=STAGE)
    wait(lambda: bool(list(path.glob(f"{STAGE}-1-*"))))
    first.send_signal(signal.SIGSTOP)
    second = start()
    wait(lambda: gate(project))
    before = [(r.id, r.status, r.revision) for r in rows(t.stage_run, project)]
    request_before = [(r.status, r.revision) for r in rows(t.request, project)]
    artifacts_before = {a.id for a in rows(t.artifact, project)}
    (path / "go").touch()
    first.send_signal(signal.SIGCONT)
    wait(lambda: any(e.type == "attempt.output_rejected" for e in rows(t.event, project)))
    assert before == [(r.id, r.status, r.revision) for r in rows(t.stage_run, project)]
    assert request_before == [(r.status, r.revision) for r in rows(t.request, project)]
    assert artifacts_before == {a.id for a in rows(t.artifact, project)}
    old = next(a for a in rows(t.attempt, project) if a.generation == 1 and a.error_kind == "crash")
    assert not [a for a in rows(t.artifact, project) if a.attempt_id == old.id]
    second.send_signal(signal.SIGTERM)
    assert second.wait(timeout=25) == 0
    prior_calls = len((path / "calls").read_text().splitlines())
    second_project = submit("continued")
    wait(lambda: gate(second_project))
    assert any(
        line.split()[-1] == str(first.pid) for line in (path / "calls").read_text().splitlines()[prior_calls:]
    )


def test_two_workers_process_twenty_requests(scenario):
    submit, start, wait, gate, rows, path = scenario
    projects = [submit(str(i)) for i in range(20)]
    workers = [start(), start()]
    wait(lambda: all(gate(project) for project in projects), timeout=50)
    for project in projects:
        runs, _ = check_chain(rows, project)
        assert len({r.step_index for r in runs}) == len(runs)
    pids = {line.split()[-1] for line in (path / "calls").read_text().splitlines()}
    assert {str(p.pid) for p in workers} <= pids


def test_sigterm_finishes_adapter_within_grace(scenario):
    submit, start, wait, gate, rows, path = scenario
    project = submit("term")
    proc = start(SLOW_STAGE=STAGE)
    wait(lambda: bool(list(path.glob(f"{STAGE}-1-*"))))
    proc.send_signal(signal.SIGTERM)
    (path / "go").touch()
    assert proc.wait(timeout=25) == 0
    attempts = rows(t.attempt, project)
    assert any(a.ended_at and a.error_kind is None for a in attempts)
