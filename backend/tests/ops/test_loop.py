from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import cast
from unittest.mock import MagicMock

from aegisflow.ops.loop import Loop


def test_tick_dispatches_and_finishes(monkeypatch):
    from aegisflow.ops import store

    engine = MagicMock()
    conn = engine.begin.return_value.__enter__.return_value
    manager = MagicMock()
    manager.status.return_value = {"services": []}
    now = datetime(2026, 1, 1, tzinfo=UTC)
    take = MagicMock(return_value={"id": "one", "action": "restart", "service": "worker", "input": {}})
    finish = MagicMock()
    monkeypatch.setattr(store, "try_worker_lock", lambda _: True)
    monkeypatch.setattr(store, "take_oldest", take)
    monkeypatch.setattr(store, "finish", finish)
    monkeypatch.setattr(store, "write_status", MagicMock())
    monkeypatch.setattr(store, "fail_interrupted", MagicMock())
    monkeypatch.setattr(store, "delete_old", MagicMock())
    conn.scalar.return_value = 0
    Loop(engine, manager, lambda: now).tick()
    manager.service_action.assert_called_once_with("worker", "restart")
    assert finish.call_args.args[1:4] == ("one", "done", None)


def test_actions_and_failure(monkeypatch):
    from aegisflow.ops import store
    from aegisflow.ops.docker import ManagerError

    engine, manager = MagicMock(), MagicMock()
    engine.begin.return_value.__enter__.return_value.scalar.return_value = 0
    manager.status.return_value = {"services": []}
    now = datetime(2026, 1, 1, tzinfo=UTC)
    commands = iter(
        [
            {"id": "a", "action": "logs", "service": "api", "input": {"lines": 200}},
            {"id": "b", "action": "cleanup_list", "service": None, "input": {}},
            {"id": "c", "action": "cleanup", "service": None, "input": {"digest": "x", "ids": ["a"]}},
            {"id": "d", "action": "start", "service": "worker", "input": {}},
            {"id": "e", "action": "check", "service": None, "input": {}},
        ]
    )
    monkeypatch.setattr(store, "try_worker_lock", lambda _: True)
    monkeypatch.setattr(store, "take_oldest", lambda *_: next(commands))
    finish = MagicMock()
    monkeypatch.setattr(store, "finish", finish)
    monkeypatch.setattr(store, "write_status", MagicMock())
    interrupted = MagicMock()
    monkeypatch.setattr(store, "fail_interrupted", interrupted)
    monkeypatch.setattr(store, "delete_old", MagicMock())
    manager.cleanup.side_effect = ManagerError("cleanup_changed")
    loop = Loop(engine, manager, lambda: now)
    for _ in range(5):
        loop.tick()
    manager.logs.assert_called_once_with("api", 200)
    manager.cleanup_list.assert_called_once()
    manager.cleanup.assert_called_once_with("x", ("a",))
    manager.service_action.assert_called_once_with("worker", "start")
    assert finish.call_args_list[2].args[2:4] == ("failed", "cleanup_changed")
    assert finish.call_args_list[3].args[2] == "done"
    interrupted.assert_called_once()


def test_certify_success_stores_profile_and_failure_keeps_case_report(monkeypatch):
    from aegisflow.ops import loop as loop_module

    passing = {"status": "certified", "cases": [{"id": "egress-closed", "status": "pass"}]}
    failing = {"status": "failed", "cases": [{"id": "egress-closed", "status": "fail"}]}
    engine, manager = MagicMock(), MagicMock()
    manager.certify.return_value = {"exitCode": 0, "report": passing}
    saved = MagicMock()
    monkeypatch.setattr(loop_module, "certify_report", saved)
    loop = Loop(engine, manager, lambda: datetime.now(UTC))
    command = {"id": "cert-1", "action": "certify", "input": {"cli": "claude"}}
    code, output = loop._execute(command)
    saved.assert_called_once_with(engine, passing)
    assert code is None and output["report"] == passing

    manager.certify.return_value = {"exitCode": 1, "report": failing}
    code, output = loop._execute(command)
    assert code == "certification_failed"
    assert output["report"] == failing
    assert saved.call_count == 1


def test_docker_unavailable_keeps_old_report(monkeypatch):
    from aegisflow.ops import store

    engine, manager = MagicMock(), MagicMock()
    manager.status.side_effect = RuntimeError("offline")
    monkeypatch.setattr(store, "try_worker_lock", lambda _: True)
    monkeypatch.setattr(store, "take_oldest", lambda *_: None)
    written = MagicMock()
    monkeypatch.setattr(store, "write_status", written)
    monkeypatch.setattr(store, "fail_interrupted", MagicMock())
    monkeypatch.setattr(store, "delete_old", MagicMock())
    engine.begin.return_value.__enter__.return_value.scalar.return_value = 0
    Loop(engine, manager, lambda: datetime.now(UTC)).tick()
    written.assert_not_called()


def test_second_instance_exits():
    engine = MagicMock()
    engine.connect.return_value.__enter__.return_value.execution_options.return_value = (
        engine.connect.return_value.__enter__.return_value
    )
    engine.connect.return_value.__enter__.return_value.scalar.return_value = False
    loop = Loop(engine, MagicMock(), lambda: datetime.now(UTC))
    assert loop.run() == 0
    engine.begin.assert_not_called()


def test_run_cleans_certification_boxes_before_first_tick(monkeypatch):
    engine, manager = MagicMock(), MagicMock()
    lock = engine.connect.return_value.__enter__.return_value
    lock.execution_options.return_value = lock
    lock.scalar.return_value = True
    loop = Loop(engine, manager, lambda: datetime.now(UTC))

    def stop_on_tick():
        loop.stopping = True

    loop.tick = stop_on_tick
    monkeypatch.setattr("aegisflow.ops.loop.time.sleep", lambda _: None)
    assert loop.run() == 0
    manager.cleanup_certifications.assert_called_once_with()


def test_certify_uses_separate_executor(monkeypatch):
    from concurrent.futures import Future

    from aegisflow.ops import loop as loop_module
    from aegisflow.ops import store

    class FakeExecutor:
        instances = []

        def __init__(self, max_workers):
            self.max_workers = max_workers
            self.instances.append(self)

        def submit(self, function, command):
            future = Future()
            future.set_result(function(command))
            return future

        def shutdown(self, wait):
            pass

    monkeypatch.setattr(loop_module, "ThreadPoolExecutor", FakeExecutor)
    monkeypatch.setattr(store, "try_worker_lock", lambda _: True)
    monkeypatch.setattr(
        store,
        "take_oldest",
        lambda *_: {"id": "cert-1", "action": "certify", "input": {"cli": "claude"}},
    )
    monkeypatch.setattr(store, "write_status", MagicMock())
    monkeypatch.setattr(store, "fail_interrupted", MagicMock())
    monkeypatch.setattr(store, "delete_old", MagicMock())
    engine, manager = MagicMock(), MagicMock()
    engine.begin.return_value.__enter__.return_value.scalar.return_value = 0
    manager.certify.return_value = {"exitCode": 1, "report": {"cases": []}}
    loop = Loop(engine, manager, lambda: datetime.now(UTC))
    loop.executor = cast(ThreadPoolExecutor, FakeExecutor(1))
    loop.tick()
    assert loop.certify_executor is not loop.executor
    assert loop.certifying is not None
    assert loop.pending is None


def test_stop_cancels_active_certification_and_saves_its_finished_result(monkeypatch):
    from concurrent.futures import Future

    from aegisflow.ops import store

    engine, manager = MagicMock(), MagicMock()
    manager.cleanup_certifications.return_value = None
    future = Future()
    command = {"id": "cert-stop", "action": "certify", "input": {"cli": "claude"}}
    loop = Loop(engine, manager, lambda: datetime.now(UTC))
    loop.certify_executor = MagicMock()
    loop._status = lambda now: True
    finished = MagicMock()
    monkeypatch.setattr(store, "finish", finished)

    def cancel():
        future.set_result(("certification_failed", {"report": {"status": "failed"}}))

    manager.cancel_certification.side_effect = cancel

    def stop_after_certification_is_queued():
        loop.certifying = (command, future)
        loop.stopping = True

    loop.tick = stop_after_certification_is_queued
    assert loop.run() == 0
    manager.cancel_certification.assert_called_once_with()
    finished.assert_called_once()
    assert finished.call_args.args[1:5] == (
        "cert-stop",
        "failed",
        "certification_failed",
        {"report": {"status": "failed"}},
    )


def test_database_errors_expire_or_recover(monkeypatch):
    from aegisflow.ops import loop as module

    for duration, expected in ((60, 1), (30, 0)):
        engine = MagicMock()
        lock = engine.connect.return_value.__enter__.return_value
        lock.execution_options.return_value = lock
        lock.scalar.return_value = True
        loop = Loop(engine, MagicMock(), lambda: datetime.now(UTC))
        elapsed = iter((0, duration))
        monkeypatch.setattr(module.time, "monotonic", lambda elapsed=elapsed: next(elapsed))
        monkeypatch.setattr(module.time, "sleep", lambda _: None)
        calls = 0

        def tick(loop=loop):
            nonlocal calls
            calls += 1
            if calls <= 2:
                raise RuntimeError("database")
            loop.stopping = True

        loop.tick = tick
        assert loop.run() == expected
        assert calls == (2 if duration == 60 else 3)


def test_lost_lock_leaves_command_for_interrupted_recovery(monkeypatch):
    from concurrent.futures import Future

    from aegisflow.ops import store

    engine = MagicMock()
    lock = engine.connect.return_value.__enter__.return_value
    lock.execution_options.return_value = lock
    lock.scalar.return_value = True
    lock.execute.side_effect = [RuntimeError("lost"), None]
    loop = Loop(engine, MagicMock(), lambda: datetime.now(UTC))
    future = Future()
    future.set_result((None, None))
    loop.pending = ({"id": "one", "action": "restart"}, future)
    finish = MagicMock()
    interrupted = MagicMock()
    monkeypatch.setattr(store, "finish", finish)
    monkeypatch.setattr(store, "fail_interrupted", interrupted)
    assert loop.run() == 1
    finish.assert_not_called()
    monkeypatch.setattr(store, "try_worker_lock", lambda _: False)
    monkeypatch.setattr(store, "write_status", MagicMock())
    monkeypatch.setattr(store, "delete_old", MagicMock())
    manager = MagicMock()
    manager.status.return_value = {"services": []}
    Loop(engine, manager, lambda: datetime.now(UTC)).tick()
    interrupted.assert_called_once()


def test_check_fails_when_docker_unavailable(monkeypatch):
    from aegisflow.ops import store

    engine, manager = MagicMock(), MagicMock()
    manager.status.side_effect = RuntimeError("offline")
    engine.begin.return_value.__enter__.return_value.scalar.return_value = 0
    monkeypatch.setattr(store, "try_worker_lock", lambda _: True)
    monkeypatch.setattr(store, "take_oldest", lambda *_: {"id": "x", "action": "check"})
    finish = MagicMock()
    monkeypatch.setattr(store, "finish", finish)
    monkeypatch.setattr(store, "fail_interrupted", MagicMock())
    monkeypatch.setattr(store, "delete_old", MagicMock())
    Loop(engine, manager, lambda: datetime.now(UTC)).tick()
    assert finish.call_args.args[2:4] == ("failed", "docker_error")


def test_status_includes_cached_data_size(monkeypatch):
    from aegisflow.ops import store

    engine, manager, sizes = MagicMock(), MagicMock(), MagicMock()
    manager.status.return_value = {"services": [], "storage": {"imagesBytes": None, "cleanableBytes": None}}
    sizes.get.return_value = 42
    write = MagicMock()
    monkeypatch.setattr(store, "write_status", write)
    monkeypatch.setattr(store, "try_worker_lock", lambda _: True)
    monkeypatch.setattr(store, "take_oldest", lambda *_: None)
    monkeypatch.setattr(store, "fail_interrupted", MagicMock())
    monkeypatch.setattr(store, "delete_old", MagicMock())
    engine.begin.return_value.__enter__.return_value.scalar.return_value = 0
    Loop(engine, manager, lambda: datetime.now(UTC), sizes=sizes).tick()
    assert write.call_args.args[1]["storage"]["dataBytes"] == 42


def test_status_reports_stored_tool_evidence(monkeypatch):
    from aegisflow.ops import store

    engine, manager = MagicMock(), MagicMock()
    conn = engine.begin.return_value.__enter__.return_value
    manager.status.return_value = {"services": []}
    monkeypatch.setattr(
        store, "tools", lambda _: [{"id": "codex", "version": "0.171.0", "state": "ready"}], raising=False
    )
    written = MagicMock()
    monkeypatch.setattr(store, "write_status", written)
    Loop(engine, manager, lambda: datetime.now(UTC))._status(datetime.now(UTC))
    assert written.call_args.args[1]["tools"] == [{"id": "codex", "version": "0.171.0", "state": "ready"}]
    assert conn is not None


def test_tools_use_latest_stored_probes_and_baseline():
    from aegisflow.ops.store import tools

    conn = MagicMock()
    conn.execute.return_value.all.return_value = [
        ("codex", "0.171.0", "enabled", True, "0.171.0"),
        ("claude", "2.1.332", "enabled", True, "2.1.319"),
    ]
    conn.scalar.return_value = {"browser_version": "Chrome 100"}
    result = {item["id"]: item for item in tools(conn)}
    assert result["codex"]["state"] == "ready"
    assert result["claude"]["state"] == "outdated"
    assert result["gitleaks"] == {"id": "gitleaks", "version": "8.30.1", "state": "ready"}
    assert result["semgrep"] == {"id": "semgrep", "version": "1.190.0", "state": "ready"}
    assert result["browser"]["version"] == "Chrome 100"


def test_shutdown_waits_until_current_command_finishes(monkeypatch):
    from aegisflow.ops import store

    engine, manager = MagicMock(), MagicMock()
    engine.connect.return_value.__enter__.return_value.execution_options.return_value = (
        engine.connect.return_value.__enter__.return_value
    )
    engine.connect.return_value.__enter__.return_value.scalar.return_value = True
    engine.begin.return_value.__enter__.return_value.scalar.return_value = 0
    manager.status.return_value = {"services": []}
    monkeypatch.setattr(store, "try_worker_lock", lambda _: True)
    monkeypatch.setattr(store, "take_oldest", lambda *_: {"id": "x", "action": "stop", "service": "worker"})
    finish = MagicMock()
    monkeypatch.setattr(store, "finish", finish)
    monkeypatch.setattr(store, "write_status", MagicMock())
    monkeypatch.setattr(store, "fail_interrupted", MagicMock())
    monkeypatch.setattr(store, "delete_old", MagicMock())
    loop = Loop(engine, manager, lambda: datetime.now(UTC))
    manager.service_action.side_effect = lambda *_: setattr(loop, "stopping", True)
    assert loop.run() == 0
    finish.assert_called_once()
    assert finish.call_args.args[2] == "done"


def test_lock_is_scoped_to_installation():
    engine = MagicMock()
    lock = engine.connect.return_value.__enter__.return_value
    lock.execution_options.return_value = lock
    lock.scalar.return_value = False
    assert Loop(engine, MagicMock(), lambda: datetime.now(UTC), install_id="my-install").run() == 0
    assert lock.scalar.call_args.args[1] == {"install": "my-install"}


def test_lock_uses_autocommit():
    engine = MagicMock()
    connection = engine.connect.return_value.__enter__.return_value
    connection.execution_options.return_value = connection
    connection.scalar.return_value = False
    assert Loop(engine, MagicMock(), lambda: datetime.now(UTC)).run() == 0
    connection.execution_options.assert_called_once_with(isolation_level="AUTOCOMMIT")


def test_service_action_refreshes_status(monkeypatch):
    from aegisflow.ops import store

    engine, manager = MagicMock(), MagicMock()
    engine.begin.return_value.__enter__.return_value.scalar.return_value = 0
    manager.status.return_value = {"services": []}
    monkeypatch.setattr(store, "try_worker_lock", lambda _: True)
    monkeypatch.setattr(store, "take_oldest", lambda *_: {"id": "a", "action": "start", "service": "worker"})
    monkeypatch.setattr(store, "finish", MagicMock())
    monkeypatch.setattr(store, "write_status", MagicMock())
    monkeypatch.setattr(store, "fail_interrupted", MagicMock())
    monkeypatch.setattr(store, "delete_old", MagicMock())
    Loop(engine, manager, lambda: datetime.now(UTC)).tick()
    assert manager.status.call_count == 2


def test_status_storage_is_cached(monkeypatch):
    from aegisflow.ops.docker import Manager

    docker = MagicMock()
    docker.run.return_value.stdout = b""
    manager = Manager(docker)
    manager.images_bytes = MagicMock(return_value=12)
    manager.cleanable_bytes = MagicMock(return_value=3)
    manager.status()
    manager.status()
    manager.images_bytes.assert_called_once()
    manager.cleanable_bytes.assert_called_once()


def test_two_real_processes(tmp_path):
    import os
    import signal
    import subprocess
    import sys
    import time
    from uuid import uuid4

    env = dict(os.environ)
    env["YUCREW_DATABASE_URL"] = env["YUCREW_TEST_DATABASE_URL"]
    env["YUCREW_DATA_DIR"] = str(tmp_path)
    env["YUCREW_INSTALL"] = "test-" + uuid4().hex
    marker = tmp_path / "ready"
    env["YUCREW_TEST_MARKER"] = str(marker)
    bootstrap = """
import os, runpy, subprocess
from pathlib import Path
import aegisflow.runtime.docker as docker
def capture(argv, stdin, timeout, **kwargs):
    Path(os.environ['YUCREW_TEST_MARKER']).touch()
    return subprocess.CompletedProcess(argv, 0, b'', b''), False, False
docker.capture = capture
runpy.run_module('aegisflow.ops', run_name='__main__')
"""
    first = subprocess.Popen([sys.executable, "-c", bootstrap], env=env)
    try:
        deadline = time.monotonic() + 20
        while not marker.exists() and time.monotonic() < deadline and first.poll() is None:
            time.sleep(0.05)
        assert marker.exists()
        second = subprocess.run([sys.executable, "-c", bootstrap], env=env, timeout=20, check=False)
        assert second.returncode == 0
        first.send_signal(signal.SIGTERM)
        assert first.wait(timeout=20) == 0
    finally:
        if first.poll() is None:
            first.kill()
            first.wait()


def test_status_continues_while_command_runs(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from datetime import timedelta
    from threading import Event

    from aegisflow.ops import store

    engine, manager = MagicMock(), MagicMock()
    engine.begin.return_value.__enter__.return_value.scalar.return_value = 0
    manager.status.return_value = {"services": []}
    started, release = Event(), Event()
    now = datetime(2026, 1, 1, tzinfo=UTC)
    clock = MagicMock(return_value=now)
    commands = iter([{"id": "x", "action": "restart", "service": "worker"}, None])
    monkeypatch.setattr(store, "try_worker_lock", lambda _: True)
    monkeypatch.setattr(store, "take_oldest", lambda *_: next(commands))
    monkeypatch.setattr(store, "finish", MagicMock())
    monkeypatch.setattr(store, "write_status", MagicMock())
    monkeypatch.setattr(store, "fail_interrupted", MagicMock())
    monkeypatch.setattr(store, "delete_old", MagicMock())

    def action(*_):
        started.set()
        assert release.wait(5)

    manager.service_action.side_effect = action
    loop = Loop(engine, manager, clock)
    with ThreadPoolExecutor(max_workers=1) as pool:
        loop.executor = pool
        try:
            loop.tick()
            assert started.wait(2)
            clock.return_value = now + timedelta(seconds=5)
            loop.tick()
            assert manager.status.call_count == 2
        finally:
            release.set()


def test_cleanup_invalidates_storage_cache():
    from aegisflow.ops.docker import Manager

    manager = Manager(MagicMock())
    manager._storage_last = 10
    manager.cleanup_list = MagicMock(return_value={"digest": "d", "items": [{"id": "a", "kind": "image"}]})
    assert manager.cleanup("d", ("a",))["removed"] == ["a"]
    assert manager._storage_last is None


def test_tools_missing_when_manifest_invalid(monkeypatch):
    from aegisflow.ops import store
    from aegisflow.quality.errors import ReportRejected

    def invalid(_root):
        raise ReportRejected("ruleset_invalid")

    monkeypatch.setattr(store, "load_checks", invalid)
    conn = MagicMock()
    conn.execute.return_value.all.return_value = []
    conn.scalar.return_value = None
    result = {item["id"]: item for item in store.tools(conn)}
    assert result["gitleaks"] == {"id": "gitleaks", "version": None, "state": "missing"}
    assert result["semgrep"] == {"id": "semgrep", "version": None, "state": "missing"}
