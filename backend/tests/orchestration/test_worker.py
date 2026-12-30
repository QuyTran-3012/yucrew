import threading
from unittest.mock import MagicMock

from aegisflow.orchestration import worker


def test_base_refresh_runs_with_repositories_and_never_in_maintenance(
    engine, db, tmp_path, monkeypatch, settings
):
    calls = []

    def refresh(*_args, **kwargs):
        calls.append(kwargs["stop"]())
        return True

    monkeypatch.setattr(worker, "refresh_one", refresh)
    monkeypatch.setattr(worker, "run_repository_operation", lambda *a, **kw: False)
    real = settings.model_copy(update={"github": "real"})
    service = worker.WorkerService(
        engine, MagicMock(), MagicMock(), MagicMock(), MagicMock(), "", data_dir=tmp_path, settings=real
    )
    monkeypatch.setattr(worker, "relay", lambda *a, **kw: 1)
    assert service._relay() == 1
    assert calls == []  # GitHub treo không được chặn vòng bảo trì
    cycle = worker.RepositoryCycle(engine, data_dir=tmp_path, settings=real)
    cycle.stop = lambda: True
    assert cycle() is True
    assert calls == [True]
    simulated = settings.model_copy(update={"github": "simulated"})
    worker.RepositoryCycle(engine, data_dir=tmp_path, settings=simulated)()
    assert calls == [True]


def test_failed_base_refresh_does_not_stop_repository_work(engine, db, tmp_path, monkeypatch, settings):
    def refresh(*_args, **_kwargs):
        raise RuntimeError("private")

    monkeypatch.setattr(worker, "refresh_one", refresh)
    monkeypatch.setattr(worker, "run_repository_operation", lambda *a, **kw: True)
    real = settings.model_copy(update={"github": "real"})
    assert worker.RepositoryCycle(engine, data_dir=tmp_path, settings=real)() is True


def test_stopping_worker_does_not_advance_requests(monkeypatch):
    service = worker.WorkerService(MagicMock(), MagicMock(), MagicMock(), MagicMock(), MagicMock(), "")

    def unexpected(*args, **kwargs):
        raise AssertionError("relay_after_stop")

    monkeypatch.setattr(worker, "relay", unexpected)
    monkeypatch.setattr(worker, "redeliver", unexpected)
    service.stopping = True
    assert service._relay() == 0 and service._redeliver() == 0


def test_maintenance_continues_after_repository_failure(monkeypatch, caplog):
    calls = []
    service = worker.WorkerService(MagicMock(), MagicMock(), MagicMock(), MagicMock(), MagicMock(), "")
    monkeypatch.setattr(service, "_beat", lambda: calls.append("beat"))

    def broken():
        calls.append("repository")
        raise ValueError("private detail")

    monkeypatch.setattr(service, "_repositories", broken)
    monkeypatch.setattr(service, "_relay", lambda: calls.append("relay"))
    monkeypatch.setattr(service, "_redeliver", lambda: calls.append("redeliver"))

    def fairness_failure():
        calls.append("fairness")
        raise ValueError("private detail")

    monkeypatch.setattr(service, "_fairness", fairness_failure)
    monkeypatch.setattr(service, "_recover", lambda: calls.append("recover"))
    monkeypatch.setattr(service, "_sweep", lambda: calls.append("sweep"))
    service.tick()
    assert calls == [
        "beat",
        "repository",
        "relay",
        "redeliver",
        "recover",
        "sweep",
        "fairness",
        "beat",
        "beat",
    ]
    assert "maintenance fairness ValueError" in caplog.text
    assert "private detail" not in caplog.text


def test_real_repository_callback_is_not_run_by_tick():
    calls = []
    service = worker.WorkerService(
        MagicMock(),
        MagicMock(),
        MagicMock(),
        MagicMock(),
        MagicMock(),
        "",
        repositories=lambda: calls.append(1) or False,
    )
    assert service._repositories() == 0
    assert calls == []


def test_repository_thread_keeps_going_and_stops_with_the_worker(db, engine, database_url, tmp_path, caplog):
    import os
    import signal
    from pathlib import Path
    from threading import current_thread, main_thread

    from aegisflow.api.blobs import BlobStore
    from aegisflow.execution.fake_adapter import FakeAdapter
    from aegisflow.orchestration.policy import EnginePolicy
    from aegisflow.orchestration.registry import load_registry

    registry = load_registry(Path(__file__).resolve().parents[3])
    threads = []

    def repositories():
        threads.append(current_thread())
        if len(threads) == 2:
            os.kill(os.getpid(), signal.SIGTERM)
        if len(threads) == 1:
            return True
        raise ValueError("private detail")

    handlers = {number: signal.getsignal(number) for number in (signal.SIGTERM, signal.SIGINT)}
    try:
        worker.WorkerService(
            engine,
            BlobStore(tmp_path),
            FakeAdapter(registry),
            registry,
            EnginePolicy(),
            database_url,
            repositories=repositories,
        ).run(False)
    finally:
        for number, handler in handlers.items():
            signal.signal(number, handler)
    assert len(threads) == 2
    assert main_thread() not in threads
    assert not threads[0].is_alive()
    assert "private detail" not in caplog.text


def test_run_until_idle_empty_queue(db, engine, tmp_path):
    from pathlib import Path

    from aegisflow.api.blobs import BlobStore
    from aegisflow.execution.fake_adapter import FakeAdapter
    from aegisflow.orchestration.policy import EnginePolicy
    from aegisflow.orchestration.registry import load_registry

    registry = load_registry(Path(__file__).resolve().parents[3])
    assert (
        worker.run_until_idle(engine, BlobStore(tmp_path), FakeAdapter(registry), registry, EnginePolicy())
        == 0
    )


def test_cli_once_reaches_plan_gate(
    client, signed_in, member_project, bind_repository, engine, database_url, tmp_path
):
    import os
    import subprocess
    import sys

    from sqlalchemy import select

    from aegisflow.db.tables import request

    projects = [member_project(f"worker-once-{n}") for n in range(2)]
    for n, project in enumerate(projects):
        bind_repository(project)
        response = client.post(
            f"/api/v1/projects/{project}/requests",
            json={
                "title": f"Worker request {n}",
                "workflow": "small-change",
                "touchesUi": False,
                "draft": False,
            },
            headers=signed_in | {"Idempotency-Key": f"worker-once-{n}"},
        )
        assert response.status_code == 201
    result = subprocess.run(
        [sys.executable, "-m", "aegisflow.orchestration.worker", "--once"],
        env=os.environ | {"YUCREW_DATABASE_URL": database_url, "YUCREW_DATA_DIR": str(tmp_path)},
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 0
    with engine.connect() as conn:
        assert set(conn.scalars(select(request.c.status).where(request.c.project_id.in_(projects)))) == {
            "waiting_approval"
        }
    assert database_url.encode() not in result.stderr


def test_cli_loop_recovers_and_stops_twice(
    client, signed_in, member_project, bind_repository, engine, database_url, tmp_path
):
    import os
    import signal
    import subprocess
    import sys
    import time

    from sqlalchemy import select, text

    from aegisflow.db.tables import request, worker_heartbeat

    project = member_project("worker-loop")
    bind_repository(project)
    env = os.environ | {"YUCREW_DATABASE_URL": database_url, "YUCREW_DATA_DIR": str(tmp_path)}
    proc = subprocess.Popen(
        [sys.executable, "-m", "aegisflow.orchestration.worker", "--loop"], env=env, stderr=subprocess.PIPE
    )

    def wait_for(predicate, timeout=25):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            assert proc.poll() is None
            if predicate():
                return
            threading.Event().wait(0.1)
        raise AssertionError("condition timed out")

    def status(title):
        with engine.connect() as conn:
            return conn.scalar(
                select(request.c.status).where(request.c.project_id == project, request.c.title == title)
            )

    def submit(title):
        response = client.post(
            f"/api/v1/projects/{project}/requests",
            json={"title": title, "workflow": "small-change", "touchesUi": False, "draft": False},
            headers=signed_in | {"Idempotency-Key": title.replace(" ", "-")},
        )
        assert response.status_code == 201

    try:
        submit("first request")
        wait_for(lambda: status("first request") == "waiting_approval")
        with engine.begin() as conn:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND pid <> pg_backend_pid()"
                )
            )
        engine.dispose()
        submit("second request")
        wait_for(lambda: status("second request") == "waiting_approval", 35)
        proc.send_signal(signal.SIGTERM)
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=10) == 0
        with engine.connect() as conn:
            assert (
                conn.scalar(
                    select(worker_heartbeat.c.stopped_at).where(
                        worker_heartbeat.c.worker_id.contains(f"-{proc.pid}-")
                    )
                )
                is not None
            )
        assert proc.stderr is not None
        stderr = proc.stderr.read()
        assert database_url.encode() not in stderr
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_paused_service_two_once_runs_claim_nothing(
    client, signed_in, member_project, bind_repository, engine, database_url, tmp_path
):
    import os
    import subprocess
    import sys

    from sqlalchemy import insert, select

    from aegisflow.db.tables import attempt, service_state

    project = member_project("worker-paused")
    bind_repository(project)
    response = client.post(
        f"/api/v1/projects/{project}/requests",
        json={"title": "Paused request", "workflow": "small-change", "touchesUi": False, "draft": False},
        headers=signed_in | {"Idempotency-Key": "paused-worker"},
    )
    assert response.status_code == 201
    with engine.begin() as conn:
        conn.execute(insert(service_state).values(paused=True))
    env = os.environ | {"YUCREW_DATABASE_URL": database_url, "YUCREW_DATA_DIR": str(tmp_path)}
    for _ in range(2):
        result = subprocess.run(
            [sys.executable, "-m", "aegisflow.orchestration.worker", "--once"],
            env=env,
            capture_output=True,
            timeout=20,
        )
        assert result.returncode == 0
    with engine.connect() as conn:
        assert conn.execute(select(attempt).where(attempt.c.project_id == project)).first() is None


def test_inline_runs_api_request_through_plan_approval(
    client, signed_in, member_project, bind_repository, engine, tmp_path
):
    from sqlalchemy import select

    from aegisflow.api.blobs import BlobStore
    from aegisflow.db.engine import etag_of
    from aegisflow.db.tables import gate, request
    from aegisflow.execution.fake import drain

    project = member_project("worker-inline")
    bind_repository(project)
    response = client.post(
        f"/api/v1/projects/{project}/requests",
        json={"title": "Inline request", "workflow": "small-change", "touchesUi": False, "draft": False},
        headers=signed_in | {"Idempotency-Key": "inline-request"},
    )
    assert response.status_code == 201
    assert drain(engine, BlobStore(tmp_path)) > 0
    with engine.connect() as conn:
        row = conn.execute(select(request).where(request.c.project_id == project)).one()
        first = conn.execute(select(gate).where(gate.c.project_id == project)).one()
    assert row.status == "waiting_approval"
    response = client.post(
        f"/api/v1/projects/{project}/requests/{row.id}/approvals",
        json={
            "gateRunId": first.gate_run_id,
            "gate": "plan",
            "revision": 1,
            "digest": first.digest,
            "decision": "approve",
        },
        headers=signed_in | {"Idempotency-Key": "inline-approve", "If-Match": etag_of(first.gate_run_id, 1)},
    )
    assert response.status_code == 200
    assert drain(engine, BlobStore(tmp_path)) > 0
    with engine.connect() as conn:
        assert conn.scalar(select(request.c.status).where(request.c.id == row.id)) == "pr_open"


def test_cli_does_not_log_database_url_or_password(database_url, tmp_path):
    import os
    import subprocess
    import sys

    password = "private" + "-password-for-test"
    url = database_url.replace("aegisflow@", f"aegisflow:{password}@")
    env = os.environ | {"YUCREW_DATABASE_URL": url, "YUCREW_DATA_DIR": str(tmp_path)}
    result = subprocess.run(
        [sys.executable, "-m", "aegisflow.orchestration.worker", "--once"],
        env=env,
        capture_output=True,
        timeout=20,
    )
    assert url.encode() not in result.stderr
    assert password.encode() not in result.stderr


def test_tick_recovers_an_expired_run_unless_it_still_runs_here(engine, commit_case):
    from datetime import timedelta

    from sqlalchemy import func, select, update

    from aegisflow.db import tables as t
    from aegisflow.orchestration.policy import EnginePolicy
    from tests.orchestration.conftest import REGISTRY

    case = commit_case()
    with engine.begin() as conn:
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.id == case.lease.attempt_id)
            .values(lease_expires_at=func.clock_timestamp() - timedelta(seconds=1))
        )
    service = worker.WorkerService(engine, case.store, MagicMock(), REGISTRY, EnginePolicy(), "")

    def status():
        with engine.connect() as conn:
            return conn.scalar(select(t.stage_run.c.status).where(t.stage_run.c.id == case.run))

    service._running.add(case.run)
    service.tick()
    assert status() == "running"
    service._running.clear()
    service._next_redelivery = 0
    service.tick()
    assert status() == "queued"


def test_main_passes_configured_budget_to_worker_and_incidents(monkeypatch, tmp_path):
    from aegisflow.orchestration import worker

    seen = []

    class Service(worker.WorkerService):
        def run(self, once):
            seen.append(self.budget)

    monkeypatch.setattr(worker, "WorkerService", Service)
    monkeypatch.setattr(worker, "load_context_config", lambda *args: None)
    monkeypatch.setattr("sys.argv", ["worker", "--once"])
    monkeypatch.setenv("YUCREW_DATABASE_URL", "postgresql+psycopg://nobody@127.0.0.1:1/aegisflow_test")
    monkeypatch.setenv("YUCREW_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("YUCREW_TIMEZONE", "UTC")
    monkeypatch.setenv("YUCREW_PROJECT_DAY_TOKENS", "123")
    monkeypatch.setenv("YUCREW_GLOBAL_DAY_TOKENS", "456")
    assert worker.main() == 0
    (budget,) = seen
    assert (budget.timezone, budget.project_day_tokens, budget.global_day_tokens) == ("UTC", 123, 456)


def test_sweep_measures_disk_before_transaction(monkeypatch, tmp_path):
    from aegisflow.api.blobs import BlobStore

    engine = MagicMock()
    service = worker.WorkerService(engine, BlobStore(tmp_path), MagicMock(), MagicMock(), MagicMock(), "")
    calls = []
    monkeypatch.setattr(worker, "disk_low", lambda path: calls.append("disk") or True)
    monkeypatch.setattr(worker, "sweep_unknown", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        worker.health, "sweep_incidents", lambda *args, **kwargs: calls.append(kwargs["disk_low"])
    )
    service._sweep()
    assert calls == ["disk", True]


def test_install_id_stable_when_started_concurrently(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    barrier = Barrier(2, timeout=5)

    def start():
        barrier.wait()
        return worker._install_id(tmp_path)

    with ThreadPoolExecutor(max_workers=2) as pool:
        ids = list(pool.map(lambda _: start(), range(2)))
    assert ids[0] == ids[1] == worker._install_id(tmp_path)
    assert (tmp_path / "runtime" / "install-id").stat().st_mode & 0o777 == 0o600


def test_runtime_maintenance_runs_independently_when_disk_low(monkeypatch):
    calls = []
    service = worker.WorkerService(
        MagicMock(), MagicMock(), MagicMock(), MagicMock(), MagicMock(), "", data_dir=MagicMock()
    )
    for name in ("_beat", "_repositories", "_relay", "_redeliver", "_recover", "_sweep", "_probe"):
        monkeypatch.setattr(service, name, lambda: None)
    monkeypatch.setattr(worker, "disk_low", lambda _: True)
    monkeypatch.setattr(worker, "retry_unknown", lambda *_, **__: calls.append("retry"))
    monkeypatch.setattr(worker, "sweep_runtime", lambda *_: calls.append("cleanup"))
    service.tick()
    assert calls == ["retry", "cleanup"]


def test_runtime_reconciliation_retries_before_next_probe(monkeypatch):
    now = [100.0]
    calls = []
    service = worker.WorkerService(
        MagicMock(), MagicMock(), MagicMock(), MagicMock(), worker.EnginePolicy(), ""
    )
    monkeypatch.setattr(worker, "monotonic", lambda: now[0])
    for name in (
        "_beat",
        "_repositories",
        "_relay",
        "_redeliver",
        "_recover",
        "_sweep",
        "_probe",
        "_fairness",
        "_library",
        "_scan_library",
    ):
        monkeypatch.setattr(service, name, lambda: None)
    monkeypatch.setattr("aegisflow.ask_manager.schedule.run_due", lambda *args: 0)
    monkeypatch.setattr("aegisflow.ask_manager.history.prune", lambda *args: 0)
    monkeypatch.setattr(worker, "retry_unknown", lambda *_, **__: calls.append(now[0]))
    service.tick()
    now[0] += 4
    service.tick()
    assert calls == [100.0]
    now[0] += 1
    service.tick()
    assert calls == [100.0, 105.0]
    assert service._next_probe == 700.0


def test_repository_cycle_passes_worker_stop_to_repository_operation(engine, db, tmp_path, monkeypatch):
    stopped = [False]
    observed = []

    def operation(*_args, **kwargs):
        observed.append(kwargs["stop"]())
        return True

    monkeypatch.setattr(worker, "run_repository_operation", operation)
    cycle = worker.RepositoryCycle(engine, data_dir=tmp_path)
    cycle.stop = lambda: stopped[0]
    cycle()
    stopped[0] = True
    cycle()
    assert observed == [False, True]


def test_repository_cycle_throttles_reconciliation_and_survives_errors(
    engine, db, tmp_path, monkeypatch, caplog
):
    from aegisflow.orchestration import worker

    now = [30.0]
    calls = []
    worked = [False]
    monkeypatch.setattr(worker, "run_repository_operation", lambda *a, **k: worked[0])

    def reconcile(*args, **kwargs):
        calls.append(now[0])
        if len(calls) == 1:
            raise ValueError("private details")

    monkeypatch.setattr(worker, "reconcile_operations", reconcile)
    cycle = worker.RepositoryCycle(engine, data_dir=tmp_path, clock=lambda: now[0])
    assert cycle() is False
    assert "ValueError" in caplog.text and "private details" not in caplog.text
    now[0] = 59.0
    cycle()
    assert len(calls) == 1
    worked[0] = True
    now[0] = 60.0
    assert cycle() is True
    assert len(calls) == 1
    worked[0] = False
    cycle()
    assert len(calls) == 2


def test_repository_cycle_runs_base_after_close_and_continues_after_failure(engine, tmp_path, monkeypatch):
    from aegisflow.orchestration import worker

    cycle = worker.RepositoryCycle(engine, data_dir=tmp_path)
    calls = []
    monkeypatch.setattr(cycle, "merge_cycle", lambda: False)
    monkeypatch.setattr(cycle, "close_cycle", lambda: calls.append("close") or False)
    monkeypatch.setattr(cycle, "base_cycle", lambda: calls.append("base") or True, raising=False)
    assert cycle() is True
    assert calls == ["close", "base"]

    def failed():
        raise ValueError("private details")

    monkeypatch.setattr(cycle, "base_cycle", failed)
    monkeypatch.setattr(worker, "run_repository_operation", lambda *args, **kwargs: True)
    assert cycle() is True


def test_bootstrap_crash_does_not_stop_repository_cycle(monkeypatch, engine, tmp_path):
    from aegisflow.orchestration import worker
    from aegisflow.settings import Settings

    calls = []

    def crash(*args, **kwargs):
        calls.append(kwargs["enabled"])
        raise RuntimeError("fake_crash")

    monkeypatch.setattr(worker, "run_bootstrap", crash)
    monkeypatch.setattr(
        worker, "run_repository_operation", lambda *a, **k: calls.append("repository") or True
    )
    cycle = worker.RepositoryCycle(
        engine, data_dir=tmp_path, settings=Settings(database_url="unused", data_dir=tmp_path, bootstrap="on")
    )
    monkeypatch.setattr(cycle, "merge_cycle", lambda: False)
    monkeypatch.setattr(cycle, "close_cycle", lambda: False)
    monkeypatch.setattr(cycle, "base_cycle", lambda: False)
    assert cycle()
    assert calls == [True, "repository"]


def test_account_thread_survives_error_and_stops(monkeypatch, caplog):
    import asyncio
    import time

    calls = []
    service = worker.WorkerService(MagicMock(), MagicMock(), MagicMock(), MagicMock(), MagicMock(), "")

    def cycle():
        calls.append(threading.current_thread())
        if len(calls) == 1:
            raise ValueError("private detail")
        service.stopping = True
        return True

    service.accounts_cycle = cycle
    original_wait = worker.Event.wait

    def wait(event, timeout=None):
        return original_wait(event, min(timeout, 0.01) if timeout else timeout)

    monkeypatch.setattr(worker.Event, "wait", wait)
    monkeypatch.setattr(service, "tick", lambda: 0)

    def run(coroutine):
        coroutine.close()
        limit = time.monotonic() + 2
        while len(calls) < 2 and time.monotonic() < limit:
            threading.Event().wait(0.01)

    monkeypatch.setattr(asyncio, "run", run)
    service.run(False)
    assert len(calls) >= 2
    assert not calls[0].is_alive()
    assert "account_cycle ValueError" in caplog.text
    assert "private detail" not in caplog.text


def test_once_caps_account_cycle(monkeypatch):
    import asyncio

    calls = []
    service = worker.WorkerService(
        MagicMock(),
        MagicMock(),
        MagicMock(),
        MagicMock(),
        MagicMock(),
        "",
        accounts_cycle=lambda: calls.append(1) or True,
    )
    monkeypatch.setattr(asyncio, "run", lambda coroutine: coroutine.close())
    service.run(True)
    assert len(calls) == 100


def test_side_threads_share_stop_deadline(monkeypatch):
    import asyncio
    import time

    release = threading.Event()
    entered = threading.Barrier(3, timeout=3)

    def blocked():
        entered.wait()
        release.wait(10)
        return False

    service = worker.WorkerService(
        MagicMock(),
        MagicMock(),
        MagicMock(),
        MagicMock(),
        MagicMock(),
        "",
        repositories=blocked,
        accounts_cycle=blocked,
    )
    monkeypatch.setattr(worker, "_SIDE_THREAD_STOP_TIMEOUT", 1.0)
    monkeypatch.setattr(service, "tick", lambda: 0)
    monkeypatch.setattr(worker.signal, "signal", lambda *_: None)

    def run(coroutine):
        coroutine.close()
        entered.wait()

    monkeypatch.setattr(asyncio, "run", run)
    started = time.monotonic()
    try:
        service.run(False)
        elapsed = time.monotonic() - started
        # Nới rộng cho máy tải nặng; cộng dồn hai hạn sẽ là 2 giây.
        assert 0.9 <= elapsed < 1.8
    finally:
        release.set()


def test_import_precedes_stage_and_retries_database_error(monkeypatch, caplog):
    import asyncio

    events = []
    service = worker.WorkerService(
        MagicMock(), MagicMock(), MagicMock(), MagicMock(), MagicMock(), "", settings=MagicMock()
    )

    def import_legacy(*_):
        events.append("import")
        if events.count("import") == 1:
            raise ConnectionError("private detail")

    class App:
        def __init__(self, **_):
            pass

        def task(self, **_):
            return lambda function: function

        def open_async(self):
            return self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def run_worker_async(self, **_):
            events.append("stage")
            service.stopping = True

    async def sleep(_):
        pass

    monkeypatch.setattr(worker, "import_legacy", import_legacy)
    monkeypatch.setattr(worker.procrastinate, "App", App)
    monkeypatch.setattr(asyncio, "sleep", sleep)
    monkeypatch.setattr(service, "tick", lambda: 0)
    monkeypatch.setattr(worker.signal, "signal", lambda *_: None)
    service.run(False)
    assert events == ["import", "import", "stage"]
    assert "worker_error ConnectionError" in caplog.text
    assert "private detail" not in caplog.text


def test_once_propagates_import_failure(monkeypatch):
    import pytest

    service = worker.WorkerService(
        MagicMock(), MagicMock(), MagicMock(), MagicMock(), MagicMock(), "", settings=MagicMock()
    )

    def fail(*_):
        raise ConnectionError()

    monkeypatch.setattr(worker, "import_legacy", fail)
    monkeypatch.setattr(worker.signal, "signal", lambda *_: None)
    with pytest.raises(ConnectionError):
        service.run(True)


def test_signin_has_own_thread_stop_and_metadata_errors(monkeypatch, caplog):
    import asyncio
    import time

    calls = []
    released = threading.Event()
    service = worker.WorkerService(MagicMock(), MagicMock(), MagicMock(), MagicMock(), MagicMock(), "")

    def signin(stop):
        calls.append(threading.current_thread())
        if len(calls) == 1:
            raise ValueError("private signin")
        released.set()
        while not stop():
            time.sleep(0.005)
        return False

    service.signin_cycle = signin
    service.accounts_cycle = lambda: False
    monkeypatch.setattr(service, "tick", lambda: 0)
    original_wait = worker.Event.wait
    monkeypatch.setattr(
        worker.Event,
        "wait",
        lambda event, timeout=None: original_wait(event, min(timeout, 0.01) if timeout else timeout),
    )

    def run(coroutine):
        coroutine.close()
        assert original_wait(released, 3)

    monkeypatch.setattr(asyncio, "run", run)
    service.run(False)
    assert len(calls) == 2
    assert not calls[0].is_alive()
    assert "signin_cycle ValueError" in caplog.text
    assert "private signin" not in caplog.text


def test_once_does_not_start_signin_thread(monkeypatch):
    import asyncio

    calls = []
    service = worker.WorkerService(
        MagicMock(),
        MagicMock(),
        MagicMock(),
        MagicMock(),
        MagicMock(),
        "",
        signin_cycle=lambda stop: calls.append(1) or False,
    )
    monkeypatch.setattr(asyncio, "run", lambda coroutine: coroutine.close())
    service.run(True)
    assert calls == []


def test_library_failure_does_not_stop_maintenance(monkeypatch, caplog):
    from aegisflow.ask_manager import library_sources

    service = worker.WorkerService(MagicMock(), MagicMock(), MagicMock(), MagicMock(), MagicMock(), "")
    calls = []

    clock = [100.0]
    attempts = []

    def fail(root):
        attempts.append(root)
        raise ValueError("private detail")

    monkeypatch.setattr(worker, "monotonic", lambda: clock[0])
    monkeypatch.setattr(library_sources, "documents", fail)
    monkeypatch.setattr(service, "_fairness", lambda: calls.append("fairness"))
    service.tick()
    assert calls == ["fairness"]
    assert "maintenance library document ValueError" in caplog.text
    assert "private detail" not in caplog.text
    service.tick()
    assert len(attempts) == 1
    clock[0] += 3600
    service.tick()
    assert len(attempts) == 2


def test_frozen_worker_does_not_stop_the_maintenance_of_others(engine, owner, member_project, monkeypatch):
    """Một kết nối treo giữ mọi khóa của phần bảo trì mới; lượt bảo trì khác vẫn chạy hết."""
    from datetime import UTC, datetime, timedelta
    from time import monotonic

    from sqlalchemy import insert, select, text

    from aegisflow.ask_manager import history
    from aegisflow.db import tables as t

    project = member_project("Frozen")
    old = datetime.now(UTC) - timedelta(days=40)
    with engine.begin() as conn:
        asked = history.start(
            conn,
            owner,
            "f" * 64,
            project,
            "manager",
            history.NewQuestion(text="Old", kind="chat", language="en"),
            now=old,
        )
        conn.execute(
            insert(t.ask_report_schedule).values(
                id="frozen",
                actor_id=owner,
                project_id=project,
                enabled=True,
                minute_of_day=0,
                timezone="UTC",
                language="en",
                revision=1,
            )
        )
    service = worker.WorkerService(engine, MagicMock(), MagicMock(), MagicMock(), MagicMock(), "")
    service._next_probe = service._next_redelivery = service._next_statistics = float("inf")
    seen = []
    for name in ("_repositories", "_relay"):
        monkeypatch.setattr(service, name, lambda: 0)
    monkeypatch.setattr(service, "_fairness", lambda: seen.append("fairness"))
    with engine.connect() as frozen, frozen.begin():
        frozen.execute(text("SELECT pg_advisory_xact_lock(70421005)"))
        history._lock(frozen, owner)
        frozen.execute(
            select(t.ask_question).where(t.ask_question.c.id == asked.question_id).with_for_update()
        )
        began = monotonic()
        service.tick()
        assert monotonic() - began < 12
        assert seen == ["fairness"]
        assert service._next_library - monotonic() < 61  # thử lại sớm, không đợi một giờ


def test_sigterm_releases_waiting_system_claim_without_grant(
    client, signed_in, member_project, bind_repository, engine, database_url, tmp_path
):
    import os
    import signal
    import subprocess
    import sys
    import time
    from datetime import UTC, datetime

    from sqlalchemy import func, select, text

    from aegisflow.db import tables as t
    from aegisflow.ops import store

    project = member_project("worker-gate-signal")
    bind_repository(project)
    with engine.begin() as conn:
        store.ask(
            conn, "signal-wait", "restart", "worker", "wait", {}, "signal-key", "owner", datetime.now(UTC)
        )
    response = client.post(
        f"/api/v1/projects/{project}/requests",
        json={"title": "queued gate", "workflow": "small-change", "touchesUi": False, "draft": False},
        headers=signed_in | {"Idempotency-Key": "queued-gate"},
    )
    assert response.status_code == 201
    env = os.environ | {"YUCREW_DATABASE_URL": database_url, "YUCREW_DATA_DIR": str(tmp_path)}
    errors = tmp_path / "worker.log"
    with errors.open("wb") as log:
        proc = subprocess.Popen(
            [sys.executable, "-m", "aegisflow.orchestration.worker", "--loop"], env=env, stderr=log
        )
    try:
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            assert proc.poll() is None, errors.read_text()[-2000:]
            with engine.connect() as conn:
                active = conn.scalar(
                    text("SELECT EXISTS (SELECT 1 FROM procrastinate_jobs WHERE status = 'doing')")
                )
            if active:
                break
            time.sleep(0.1)
        else:
            raise AssertionError("worker did not fetch stage")
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=5) == 0
        with engine.connect() as conn:
            assert (
                conn.scalar(select(t.stage_run.c.status).where(t.stage_run.c.project_id == project))
                == "queued"
            )
            assert (
                conn.scalar(
                    select(func.count()).select_from(t.attempt).where(t.attempt.c.project_id == project)
                )
                == 0
            )
            assert (
                conn.scalar(
                    select(func.count())
                    .select_from(t.retry_grant)
                    .where(t.retry_grant.c.project_id == project)
                )
                == 0
            )
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
