import json

import pytest

from aegisflow.runtime.login import LoginRejected, borrow_login, read_login


def payload(account="one", token="initial"):
    return json.dumps(
        {
            "auth_mode": "chatgpt",
            "OPENAI_API_KEY": None,
            "tokens": {
                "id_token": token,
                "access_token": token,
                "refresh_token": token,
                "account_id": account,
            },
            "last_refresh": "now",
        }
    ).encode()


def legacy(root, raw=None):
    folder = root / "runtime/accounts" / ("a" * 32)
    folder.mkdir(parents=True)
    (folder / "auth.json").write_bytes(payload())
    (folder / "login.run").write_text("b" * 16)
    copy = root / "runtime" / ("b" * 16) / "home/codex/auth.json"
    copy.parent.mkdir(parents=True)
    if raw is not None:
        copy.write_bytes(raw)
    return folder, copy


def borrow(root, run="c" * 16, **kwargs):
    return borrow_login(root, "a" * 32, run, stop=lambda: False, wait_s=1, alive=lambda _: False, **kwargs)


def test_loan_refresh_and_recovery(tmp_path):
    folder, copy = legacy(tmp_path, payload(token="refreshed"))
    with borrow(tmp_path) as loan:
        assert read_login(loan.login_dir / "auth.json") == payload(token="refreshed")
        assert not copy.exists()
    assert not (folder / "login.run").exists()


def test_foreign_copy_does_not_replace_login(tmp_path):
    folder, copy = legacy(tmp_path, payload(account="other"))
    with borrow(tmp_path):
        assert read_login(folder / "login/auth.json") == payload()
    assert not copy.exists()
    assert not (folder / "login.run").exists()


def test_cleanup_identifies_marked_run(tmp_path):
    from aegisflow.runtime.cleanup import _marked_runs

    folder, _ = legacy(tmp_path)
    runs = folder / "login.runs"
    runs.mkdir()
    (runs / ("c" * 16)).touch()
    assert _marked_runs(tmp_path) == {"b" * 16, "c" * 16}


@pytest.mark.parametrize("invalid", [b"{}", b"x" * 65537, None])
def test_invalid_copies_preserve_stored_login(tmp_path, invalid):
    folder, copy = legacy(tmp_path, invalid)
    if invalid is None:
        copy.symlink_to(folder / "auth.json")
    with borrow(tmp_path):
        assert read_login(folder / "login/auth.json") == payload()
        assert not (folder / "login.run").exists()


def test_live_marker_and_stop_refuse_loan(tmp_path):
    legacy(tmp_path)
    for stop, alive in ((lambda: True, lambda _: False), (lambda: False, lambda _: True)):
        with pytest.raises(LoginRejected, match="login_busy"):
            with borrow_login(tmp_path, "a" * 32, "c" * 16, stop=stop, wait_s=0, alive=alive):
                pytest.fail("loan should be refused")


def test_atomic_replace_failure_preserves_original(tmp_path, monkeypatch):
    import aegisflow.runtime.login as login

    folder, _ = legacy(tmp_path, payload(token="changed"))

    def fail(*args):
        raise OSError("failure")

    monkeypatch.setattr(login.os, "replace", fail)
    with pytest.raises(OSError):
        with borrow(tmp_path):
            pytest.fail("replace must fail")
    assert read_login(folder / "auth.json") == payload()
    assert (folder / "login.run").exists()


def _hold_login(root, ready, release):
    with borrow(root, "b" * 16) as loan:
        (loan.login_dir / "auth.json").write_bytes(payload(token="refreshed"))
        ready.set()
        release.wait(5)
        loan.finished()


def test_second_process_waits_and_reads_refreshed_login(tmp_path):
    import multiprocessing
    import threading

    folder, _ = legacy(tmp_path)
    (folder / "login.run").unlink()
    ready, release = multiprocessing.Event(), multiprocessing.Event()
    process = multiprocessing.Process(target=_hold_login, args=(tmp_path, ready, release))
    process.start()
    try:
        assert ready.wait(5)
        stopped = threading.Event()
        stopper = threading.Timer(0.2, stopped.set)
        stopper.start()
        try:
            with pytest.raises(LoginRejected, match="login_busy"):
                with borrow_login(
                    tmp_path, "a" * 32, "c" * 16, stop=stopped.is_set, wait_s=5, alive=lambda _: True
                ):
                    pytest.fail("must stop")
        finally:
            stopper.cancel()
        timer = threading.Timer(0.2, release.set)
        timer.start()
        try:
            with borrow(tmp_path):
                assert read_login(folder / "login/auth.json") == payload(token="refreshed")
        finally:
            timer.cancel()
        process.join(5)
        assert process.exitcode == 0
    finally:
        if process.is_alive():
            process.kill()
            process.join()


def test_killed_process_recovers_refreshed_login(tmp_path):
    import multiprocessing

    folder, _ = legacy(tmp_path)
    (folder / "login.run").unlink()
    ready, release = multiprocessing.Event(), multiprocessing.Event()
    process = multiprocessing.Process(target=_hold_login, args=(tmp_path, ready, release))
    process.start()
    try:
        assert ready.wait(5)
        process.kill()
        process.join(5)
        with borrow(tmp_path):
            assert read_login(folder / "login/auth.json") == payload(token="refreshed")
        assert not (folder / "login.runs" / ("b" * 16)).exists()
    finally:
        if process.is_alive():
            process.kill()
            process.join()


def test_foreign_leftover_does_not_lock_the_account(tmp_path):
    folder, _ = legacy(tmp_path, payload(account="other"))
    with borrow(tmp_path):
        assert read_login(folder / "login/auth.json") == payload()
