"""Hai repository dùng chung đăng nhập qua adapter và tài nguyên giả."""

import threading
from types import SimpleNamespace

import pytest

from aegisflow.runtime import cli_adapter as module
from aegisflow.runtime.driver import driver_for
from tests.runtime.test_claude_adapter import fake_adapter
from tests.runtime.test_parallel_login import fresh_payload, prepare


@pytest.mark.parametrize("kind,cli", [("chatgpt", "codex"), ("claude_login", "claude")])
@pytest.mark.parametrize("cancel", [False, True])
def test_two_repositories_share_login_and_stop_independently(tmp_path, monkeypatch, kind, cli, cancel):
    root = tmp_path / "shared"
    account = prepare(root, kind, fresh_payload() if cli == "codex" else b"opaque")
    barrier = threading.Barrier(2, timeout=5)
    entered = [threading.Event(), threading.Event()]
    release, stop = threading.Event(), threading.Event()
    results = [None, None]

    def controller(_docker, session, _broker, *, stop, loan, **kwargs):
        index = int(session.request_id[-1])
        assert loan.login_dir == account / "login"
        loan.model_answered()
        entered[index].set()
        barrier.wait()
        while not release.wait(0.01):
            if stop.is_set():
                break
        loan.finished()
        return SimpleNamespace(
            extinction="confirmed", exit_code=0, reason="stopped" if stop.is_set() else "exited"
        )

    adapters = []
    for index in range(2):
        adapter, data = fake_adapter(
            tmp_path / str(index),
            monkeypatch,
            controller,
            account_row={
                "kind": kind,
                "custom_origin": None,
                "api_path": None,
                "auth_style": None,
            },
        )
        adapter.account_id = "a" * 32
        adapter.driver = driver_for(cli)
        adapter.settings = adapter.settings.model_copy(update={"data_dir": root})
        data = data.model_copy(
            update={
                "project_id": f"project-{index}",
                "request_id": f"request-{index}",
                "attempt_id": f"attempt-{index}",
            }
        )
        adapters.append((adapter, data))
    monkeypatch.setattr(module, "run_alive", lambda *_: True)

    def run(index):
        adapter, data = adapters[index]
        results[index] = adapter.run(
            data, tmp_path / f"out-{index}", stop.is_set if index == 0 else lambda: False
        )

    threads = [threading.Thread(target=run, args=(index,)) for index in range(2)]
    try:
        threads[0].start()
        assert entered[0].wait(4)
        threads[1].start()
        assert entered[1].wait(4)
        if cancel:
            stop.set()
            threads[0].join(4)
            assert not threads[0].is_alive() and threads[1].is_alive()
        release.set()
        for thread in threads:
            thread.join(4)
        assert all(not thread.is_alive() for thread in threads)
        assert results[1] is not None and results[1].error_kind is None
        assert results[0] is not None and results[0].error_kind == ("crash" if cancel else None)
        assert tuple((account / "login.runs").iterdir()) == ()
    finally:
        release.set()
        stop.set()
        for thread in threads:
            if thread.ident is not None:
                thread.join(4)
