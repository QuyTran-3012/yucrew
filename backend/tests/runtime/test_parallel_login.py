"""Khoản mượn dùng flock thật, không cần CLI hay mạng."""

import base64
import json
import multiprocessing as mp
from datetime import UTC, datetime, timedelta

import pytest

from aegisflow.runtime.login import LoginRejected, borrow_login
from tests.runtime.test_login import payload


def fresh_payload(*, expiry=5000, age=0):
    data = json.loads(payload())
    claims = (
        base64.urlsafe_b64encode(json.dumps({"exp": datetime.now(UTC).timestamp() + expiry}).encode())
        .decode()
        .rstrip("=")
    )
    data["tokens"]["access_token"] = ".".join(("header", claims, "signature"))
    data["last_refresh"] = (datetime.now(UTC) - timedelta(seconds=age)).isoformat()
    return json.dumps(data).encode()


def prepare(root, kind, raw):
    account = root / "runtime/accounts" / ("a" * 32)
    login = account / "login"
    login.mkdir(mode=0o700, parents=True)
    file = login / ("auth.json" if kind == "chatgpt" else ".credentials.json")
    file.write_bytes(raw)
    file.chmod(0o600)
    return account


def holder(root, kind, answered, ready, release):
    with borrow_login(
        root, "a" * 32, "b" * 16, kind=kind, stop=lambda: False, wait_s=2, alive=lambda _: False
    ) as loan:
        if answered:
            loan.model_answered()
        ready.set()
        assert release.wait(10)


@pytest.mark.parametrize(
    "kind,raw,answered,shared",
    [
        ("chatgpt", lambda: fresh_payload(), False, True),
        ("chatgpt", lambda: fresh_payload(expiry=4490), False, False),
        ("chatgpt", lambda: fresh_payload(age=7 * 86400 + 1), False, False),
        ("chatgpt", payload, False, False),
        ("claude_login", lambda: b"opaque", False, False),
        ("claude_login", lambda: b"opaque", True, True),
    ],
)
def test_process_loan_table_and_kernel_release(tmp_path, kind, raw, answered, shared):
    # Tạo lúc chạy: hạn tính từ lúc gom test thì cả bộ chạy lâu là hết hạn.
    account = prepare(tmp_path, kind, raw())
    ready, release = mp.Event(), mp.Event()
    process = mp.Process(target=holder, args=(tmp_path, kind, answered, ready, release))
    process.start()
    try:
        assert ready.wait(4)

        def second(exclusive=False):
            return borrow_login(
                tmp_path,
                "a" * 32,
                "c" * 16,
                kind=kind,
                stop=lambda: False,
                wait_s=0,
                alive=lambda _: True,
                exclusive=exclusive,
            )

        if shared:
            with second():
                assert {p.name for p in (account / "login.runs").iterdir()} == {"b" * 16, "c" * 16}
        else:
            with pytest.raises(LoginRejected, match="login_busy"):
                with second():
                    pytest.fail("exclusive holder joined")
        with pytest.raises(LoginRejected, match="login_busy"):
            with second(exclusive=True):
                pytest.fail("exclusive acquired with live holder")
        process.kill()
        process.join(4)
        with borrow_login(
            tmp_path,
            "a" * 32,
            "d" * 16,
            kind=kind,
            stop=lambda: False,
            wait_s=0,
            alive=lambda _: False,
            exclusive=True,
        ):
            assert not (account / "login.runs" / ("b" * 16)).exists()
    finally:
        if process.is_alive():
            process.kill()
        process.join(4)


@pytest.mark.parametrize("point", ["directory", "rename", "target_synced", "account_synced"])
def test_move_survives_each_crash_step(tmp_path, point):
    from aegisflow.runtime.login import migrate_codex_login, read_login

    account = tmp_path / "runtime/accounts" / ("a" * 32)
    account.mkdir(parents=True)
    original = payload()
    (account / "auth.json").write_bytes(original)

    def crash(at):
        if at == point:
            raise RuntimeError("interrupted")

    with pytest.raises(RuntimeError, match="interrupted"):
        migrate_codex_login(account, crash)
    assert any(
        p.exists() and read_login(p) == original for p in (account / "auth.json", account / "login/auth.json")
    )
    migrate_codex_login(account)
    migrate_codex_login(account)
    assert read_login(account / "login/auth.json") == original
    assert not (account / "auth.json").exists()


@pytest.mark.parametrize(
    "expiry,age,expected",
    [(4501, 0, True), (4500, 0, False), (7200, 604799, True), (7200, 604800, False), (7200, -1, False)],
)
def test_freshness_boundaries(tmp_path, monkeypatch, expiry, age, expected):
    import aegisflow.runtime.login as login

    now = datetime(2026, 12, 29, tzinfo=UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    data = json.loads(payload())
    claims = (
        base64.urlsafe_b64encode(json.dumps({"exp": now.timestamp() + expiry}).encode()).decode().rstrip("=")
    )
    data["tokens"]["access_token"] = ".".join(("header", claims, "signature"))
    data["last_refresh"] = (now - timedelta(seconds=age)).isoformat()
    account = prepare(tmp_path, "chatgpt", json.dumps(data).encode())
    monkeypatch.setattr(login, "datetime", Clock)
    assert login.codex_login_fresh(account) == expected


@pytest.mark.parametrize("field", ["last_refresh", "exp"])
def test_missing_freshness_uses_exclusive_loan(tmp_path, field):
    data = json.loads(fresh_payload())
    if field == "last_refresh":
        del data[field]
    else:
        data["tokens"]["access_token"] = "unreadable"
    prepare(tmp_path, "chatgpt", json.dumps(data).encode())
    with borrow_login(tmp_path, "a" * 32, "b" * 16, stop=lambda: False, wait_s=0, alive=lambda _: True):
        with pytest.raises(LoginRejected, match="login_busy"):
            with borrow_login(
                tmp_path, "a" * 32, "c" * 16, stop=lambda: False, wait_s=0, alive=lambda _: True
            ):
                pytest.fail("uncertain freshness joined")


def test_only_real_model_answer_allows_shared_claude_loan():
    from aegisflow.runtime import controller

    cases = (
        ({"type": "assistant"}, False),
        ({"type": "assistant", "message": {"model": "<synthetic>"}}, False),
        ({"type": "assistant", "isApiErrorMessage": True, "message": {"model": "fake"}}, False),
        ({"type": "assistant", "message": {"model": "fake"}}, True),
        ({"type": "system", "message": {"model": "fake"}}, False),
    )
    for event, expected in cases:
        assert controller._model_answer(json.dumps(event).encode()) == expected
    assert not controller._model_answer(b"invalid")


@pytest.mark.parametrize(
    "kind,raw,state,joins",
    [
        ("chatgpt", payload, b"exclusive", False),
        ("claude_login", lambda: b"opaque", b"exclusive", False),
        ("claude_login", lambda: b"opaque", b"shared", True),
    ],
)
def test_live_container_outlasts_dead_worker_lock(tmp_path, kind, raw, state, joins):
    """Worker chết thì kernel nhả khóa, nhưng hộp của nó vẫn có thể đang làm mới đăng nhập."""
    account = prepare(tmp_path, kind, raw())
    (account / "login.runs").mkdir(mode=0o700)
    (account / "login.runs" / ("b" * 16)).write_bytes(state)
    refresh = account / "login/.oauth_refresh.lock"
    refresh.mkdir()

    def borrow(exclusive=False):
        return borrow_login(
            tmp_path,
            "a" * 32,
            "c" * 16,
            kind=kind,
            stop=lambda: False,
            wait_s=0,
            alive=lambda _: True,
            exclusive=exclusive,
        )

    if joins:
        with borrow():
            assert refresh.is_dir()
    else:
        with pytest.raises(LoginRejected, match="login_busy"):
            with borrow():
                pytest.fail("joined a live exclusive run")
    with pytest.raises(LoginRejected, match="login_busy"):
        with borrow(exclusive=True):
            pytest.fail("exclusive with a live run")
    assert refresh.is_dir()


def test_answer_is_found_while_the_box_is_still_writing(tmp_path):
    from aegisflow.runtime.controller import _find_answer
    from aegisflow.runtime.spool import SpoolHeader, SpoolWriter

    path = tmp_path / "spool"
    assert _find_answer(path, 0) == (False, 0)
    path.touch(mode=0o600)
    assert _find_answer(path, 0) == (False, 0)
    path.unlink()
    writer = SpoolWriter(path, SpoolHeader("a", 1, 1, "c"), max_bytes=10_000)
    answer = json.dumps({"type": "assistant", "message": {"model": "claude"}}).encode()
    writer.append("stdout", json.dumps({"type": "system", "subtype": "init"}).encode())
    writer.append("stderr", answer)
    assert _find_answer(path, 0) == (False, 3)
    writer.append("stdout", answer)
    assert _find_answer(path, 3) == (True, 4)
