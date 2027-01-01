import concurrent.futures
import json
import subprocess
import sys
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import insert, select, update

from aegisflow.db import tables as t
from aegisflow.runtime import account_signin as s
from aegisflow.runtime import accounts as a
from aegisflow.runtime.sealed_box import WorkerBox
from tests.api.conftest import *  # noqa: F403
from tests.runtime.test_signin_pty import eventually, fake


@pytest.fixture
def owner(engine, db):
    owner = uuid4().hex
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id=owner, name="Owner", kind="owner"))
    return owner


def login(identity="person"):
    import base64

    claims = base64.urlsafe_b64encode(json.dumps({"sub": identity}).encode()).decode().rstrip("=")
    token = "fake." + claims + "." + uuid4().hex
    return json.dumps(
        {
            "auth_mode": "chatgpt",
            "OPENAI_API_KEY": None,
            "last_refresh": "2026-12-26",
            "tokens": {
                "id_token": token,
                "access_token": uuid4().hex,
                "refresh_token": uuid4().hex,
                "account_id": "account-" + identity,
            },
        }
    ).encode()


def create(engine, owner, cli="claude", **kwargs):
    kwargs.setdefault("method", "paste" if cli == "claude" else "device")
    with engine.begin() as conn:
        return s.create_session(conn, owner, cli, "Test", **kwargs)


def test_claude_browser_link_cancel_and_no_code(engine, db, tmp_path, owner):
    box = WorkerBox(engine, tmp_path)
    session = create(engine, owner, "claude", method="browser")
    binary = fake(
        tmp_path,
        """import os, subprocess, time
link = "https://claude.com/cai/oauth/authorize?redirect_uri=http%3A%2F%2Flocalhost%3A1234%2Fcallback"
subprocess.run([os.environ["BROWSER"], link], check=True)
print("https://claude.ai/oauth/authorize", flush=True)
while True: time.sleep(1)
""",
    )
    with concurrent.futures.ThreadPoolExecutor() as pool:
        work = pool.submit(s.run_session, engine, tmp_path, box, session["id"], "worker", binary)
        eventually(lambda: read(engine, owner, session)["state"] == "waiting")
        current = read(engine, owner, session)
        assert current["checked_link"].startswith("https://claude.com/")
        with engine.begin() as conn, pytest.raises(a.AccountError, match="code_not_requested"):
            s.submit_code(conn, owner, session["id"], current["revision"], "anything")
        with engine.begin() as conn:
            s.cancel_session(conn, owner, session["id"], current["revision"])
        assert work.result(timeout=8)
    assert not (tmp_path / "runtime/signin" / session["id"]).exists()


def test_codex_browser_port_busy(engine, db, tmp_path, owner):
    import socket

    box = WorkerBox(engine, tmp_path)
    session = create(engine, owner, "codex", method="browser")
    binary = fake(tmp_path, "raise AssertionError('must not start')\n")
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 1455))
        listener.listen()
        assert s.run_session(engine, tmp_path, box, session["id"], "worker", binary)
    assert read(engine, owner, session)["result_code"] == "signin_port_busy"


def test_claude_browser_missing_link(engine, db, tmp_path, owner, monkeypatch):
    from aegisflow.runtime import account_cycle

    ticks = iter(range(100))
    monkeypatch.setattr(account_cycle, "monotonic", lambda: next(ticks))
    box = WorkerBox(engine, tmp_path)
    session = create(engine, owner, "claude", method="browser")
    binary = fake(
        tmp_path, "import time\nprint('https://claude.ai/oauth/authorize', flush=True)\ntime.sleep(30)\n"
    )
    assert s.run_session(engine, tmp_path, box, session["id"], "worker", binary)
    assert read(engine, owner, session)["result_code"] == "link_missing"


def test_claude_cancel_ends_status_check(engine, db, tmp_path, owner):
    box = WorkerBox(engine, tmp_path)
    session = create(engine, owner, "claude", method="paste")
    marker = tmp_path / "status-running"
    binary = fake(
        tmp_path,
        f"""import os, sys, time
from pathlib import Path
if sys.argv[1:] == ["auth", "status"]:
 Path({str(marker)!r}).touch()
 time.sleep(30)
else:
 print("https://claude.ai/oauth/authorize?redirect_uri="
       "https%3A%2F%2Fplatform.claude.com%2Foauth%2Fcode%2Fcallback", flush=True)
 p = Path(os.environ["CLAUDE_SECURESTORAGE_CONFIG_DIR"]) / ".credentials.json"
 p.write_text("fake"); p.chmod(0o600)
""",
    )
    with concurrent.futures.ThreadPoolExecutor() as pool:
        work = pool.submit(s.run_session, engine, tmp_path, box, session["id"], "worker", binary)
        eventually(marker.exists)
        current = read(engine, owner, session)
        with engine.begin() as conn:
            s.cancel_session(conn, owner, session["id"], current["revision"])
        assert work.result(timeout=3)
    assert read(engine, owner, session)["state"] == "cancelled"


def test_claude_status_check_renews_lease(engine, db, tmp_path, owner):
    box = WorkerBox(engine, tmp_path)
    session = create(engine, owner, "claude", method="paste")
    binary = fake(
        tmp_path,
        """import os, sys, time
from pathlib import Path
if sys.argv[1:] == ["auth", "status"]:
 time.sleep(11)
else:
 print("https://claude.ai/oauth/authorize?redirect_uri="
       "https%3A%2F%2Fplatform.claude.com%2Foauth%2Fcode%2Fcallback", flush=True)
 p = Path(os.environ["CLAUDE_SECURESTORAGE_CONFIG_DIR"]) / ".credentials.json"
 p.write_text("fake"); p.chmod(0o600)
""",
    )
    assert s.run_session(engine, tmp_path, box, session["id"], "worker", binary)
    assert read(engine, owner, session)["state"] == "signed_in"


def test_codex_browser_complete(engine, db, tmp_path, owner):
    box = WorkerBox(engine, tmp_path)
    session = create(engine, owner, "codex", method="browser")
    raw = login()
    binary = fake(
        tmp_path,
        f"""import os, sys
from pathlib import Path
assert sys.argv[1:] == ["login"]
print("Starting local login server on http://localhost:1455.\\n"
      "https://auth.openai.com/oauth/authorize", flush=True)
Path(os.environ["CODEX_HOME"], "auth.json").write_bytes({raw!r})
""",
    )
    assert s.run_session(engine, tmp_path, box, session["id"], "worker", binary)
    assert read(engine, owner, session)["state"] == "signed_in"
    with engine.connect() as conn:
        assert conn.execute(select(t.runtime_account.c.kind)).scalar_one() == "chatgpt"


def test_claude_signin_again_reconciles_stale_login_marker(engine, db, tmp_path, owner, monkeypatch):
    from aegisflow.runtime import login as login_module

    def directory(name):
        path = tmp_path / name
        path.mkdir(mode=0o700)
        credential = path / ".credentials.json"
        credential.write_text("fake")
        credential.chmod(0o600)
        return path

    first = create(engine, owner, "claude", method="browser")
    account = s.finish_signin(engine, tmp_path, first["id"], directory("first"))
    marker = tmp_path / "runtime/accounts" / account / "login.run"
    marker.write_text("a" * 16)
    second = create(engine, owner, "claude", method="browser", account_id=account)
    monkeypatch.setattr(login_module, "run_alive", lambda *_: False)
    assert s.finish_signin(engine, tmp_path, second["id"], directory("second")) == account
    assert not marker.exists()


def test_claude_signin_store_receives_live_run_check(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from datetime import datetime
    from typing import cast

    from sqlalchemy import Engine

    instant = datetime.now(UTC)
    row = {
        "state": "waiting",
        "worker_id": None,
        "expires_at": instant + timedelta(minutes=1),
        "cli": "claude",
        "method": "browser",
        "target_account_id": None,
        "label": "Test",
    }

    class FakeEngine:
        def begin(self):
            return nullcontext(object())

    seen = {}
    monkeypatch.setattr(a, "_account_guard", lambda *_: nullcontext())
    monkeypatch.setattr(a, "_row", lambda *_: row)
    monkeypatch.setattr(a, "_now", lambda *_: instant)
    monkeypatch.setattr(s, "_change", lambda *_, **__: None)
    monkeypatch.setattr(a, "store_signin", lambda *_, **kwargs: seen.update(kwargs) or "saved")
    engine = cast(Engine, FakeEngine())
    assert s.finish_signin(engine, tmp_path, "session", tmp_path / "login") == "saved"
    assert callable(seen.get("alive"))
    with pytest.raises(a.AccountError, match="credential_changed"):
        s.finish_signin(engine, tmp_path, "session", b"invalid-kind")


@pytest.mark.parametrize("cli", ["claude", "codex"])
@pytest.mark.parametrize("reason", ["cancel", "expired", "stop"])
def test_browser_end_frees_listener(engine, db, tmp_path, owner, cli, reason, monkeypatch):
    import socket
    from urllib.parse import parse_qs, urlsplit

    box = WorkerBox(engine, tmp_path)
    session = create(engine, owner, cli, method="browser")
    binary = fake(
        tmp_path,
        f"""import os, socket, subprocess, time
s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(("127.0.0.1", {1455 if cli == "codex" else 0})); s.listen()
port = s.getsockname()[1]
if {cli!r} == "claude":
 link = ("https://claude.com/cai/oauth/authorize?redirect_uri=http%3A%2F%2Flocalhost%3A"
         + str(port) + "%2Fcallback")
 subprocess.run([os.environ["BROWSER"], link], check=True)
else:
 print("Starting local login server on http://localhost:1455.\\n"
       "https://auth.openai.com/oauth/authorize", flush=True)
while True: time.sleep(1)
""",
    )
    stop = threading.Event()
    clock = [None]
    original_now = a._now
    monkeypatch.setattr(a, "_now", lambda conn, now: clock[0] or original_now(conn, now))
    with concurrent.futures.ThreadPoolExecutor() as pool:
        work = pool.submit(
            s.run_session, engine, tmp_path, box, session["id"], "worker", binary, stop=stop.is_set
        )
        eventually(lambda: read(engine, owner, session)["state"] == "waiting")
        current = read(engine, owner, session)
        redirect = parse_qs(urlsplit(current["checked_link"]).query).get("redirect_uri", [""])[0]
        port = 1455 if cli == "codex" else urlsplit(redirect).port
        if reason == "cancel":
            with engine.begin() as conn:
                s.cancel_session(conn, owner, session["id"], current["revision"])
        elif reason == "expired":
            clock[0] = session["expires_at"]
        else:
            stop.set()
        assert work.result(timeout=8)
    assert (
        read(engine, owner, session)["state"]
        == {"cancel": "cancelled", "expired": "expired", "stop": "failed"}[reason]
    )
    # Kết nối cũ của ứng dụng khác trên cổng không tính; cổng còn người nghe thì vẫn báo lỗi ở đây.
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind(("127.0.0.1", port))


@pytest.mark.parametrize("method", ["browser", "paste"])
def test_claude_login_complete(engine, db, tmp_path, owner, method, caplog):
    import hashlib
    import socket
    from urllib.parse import parse_qs, urlsplit

    box = WorkerBox(engine, tmp_path)
    session = create(engine, owner, "claude", method=method)
    code = "code-" + uuid4().hex
    digest = hashlib.sha256(code.encode()).hexdigest()
    status_marker = tmp_path / "status-checked"
    binary = fake(
        tmp_path,
        f"""import hashlib, os, socket, subprocess, sys, tty
from pathlib import Path
if sys.argv[1:] == ["auth", "status"]:
 Path({str(status_marker)!r}).touch(); sys.exit(0)
assert sys.argv[1:] == ["auth", "login"]
if {method!r} == "browser":
 s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen()
 port = s.getsockname()[1]
 link = ("https://claude.com/cai/oauth/authorize?redirect_uri=http%3A%2F%2Flocalhost%3A"
         + str(port) + "%2Fcallback")
 subprocess.run([os.environ["BROWSER"], link], check=True)
 print("https://claude.ai/oauth/authorize", flush=True)
 client, _ = s.accept(); client.close(); s.close()
else:
 tty.setraw(0)
 def field():
  b = b""
  while True:
   ch = os.read(0, 1)
   if ch == b"\\r": return b.decode()
   b += ch
 link = "https://claude.ai/oauth/authorize?redirect_uri=https%3A%2F%2Fplatform.claude.com%2Foauth%2Fcode%2Fcallback"
 os.write(1, (link + "\\nPaste code here if prompted\\n").encode())
 while hashlib.sha256(field().encode()).hexdigest() != {digest!r}:
  os.write(1, b"OAuth error\\nPress Enter to retry\\n"); field()
  os.write(1, (link + "\\nPaste code here if prompted\\n").encode())
p = Path(os.environ["CLAUDE_SECURESTORAGE_CONFIG_DIR"]) / ".credentials.json"
p.write_text("ok"); p.chmod(0o600)
""",
    )
    with concurrent.futures.ThreadPoolExecutor() as pool:
        work = pool.submit(s.run_session, engine, tmp_path, box, session["id"], "worker", binary)
        eventually(lambda: read(engine, owner, session)["state"] == "waiting")
        current = read(engine, owner, session)
        if method == "browser":
            redirect = parse_qs(urlsplit(current["checked_link"]).query)["redirect_uri"][0]
            with socket.create_connection(("127.0.0.1", urlsplit(redirect).port), timeout=2):
                pass
        else:
            with engine.begin() as conn:
                s.submit_code(conn, owner, session["id"], current["revision"], "wrong")
            eventually(lambda: read(engine, owner, session)["result_code"] == "code_rejected")
            current = read(engine, owner, session)
            with engine.begin() as conn:
                s.submit_code(conn, owner, session["id"], current["revision"], code)
        assert work.result(timeout=10)
    assert read(engine, owner, session)["state"] == "signed_in"
    assert status_marker.exists()
    with engine.connect() as conn:
        account = conn.execute(select(t.runtime_account)).mappings().one()
        assert account["kind"] == "claude_login"
        db_leak = any(code in str(conn.execute(select(table)).all()) for table in t.metadata.sorted_tables)
    file_leak = any(code.encode() in path.read_bytes() for path in tmp_path.rglob("*") if path.is_file())
    log_leak = code in caplog.text
    assert not db_leak and not file_leak and not log_leak


def read(engine, owner, session):
    with engine.connect() as conn:
        return s.read_session(conn, owner, session["id"])


def cli_script(tmp_path, cli, secret, code=None):
    if cli == "codex":
        return fake(
            tmp_path,
            "from pathlib import Path\nimport os\n"
            'print("https://auth.openai.com/codex/device\\nABCD-12345", flush=True)\n'
            f'Path(os.environ["CODEX_HOME"], "auth.json").write_bytes({secret!r})\n',
        )
    screens = json.loads((Path(__file__).parent / "claude_signin_screen.json").read_text())
    screens[0] = (
        "https://claude.ai/oauth/authorize?redirect_uri=https%3A%2F%2Fplatform.claude.com%2Foauth%2Fcode%2Fcallback\n"
        "Paste code here if prompted\n"
    )
    screens[2] = screens[0]
    return fake(
        tmp_path,
        f"""import os, sys, tty
from pathlib import Path
if sys.argv[1:] == ["auth", "status"]:
    print('{{"loggedIn":true}}')
    sys.exit(0)
tty.setraw(0)
screens = {screens!r}
code = {code!r}
secret = {secret.decode()!r}
def show(text):
    os.write(1, text.encode())
def read_field():
    result = b''
    while True:
        char = os.read(0, 1)
        if char == b'\\r': return result.decode()
        result += char
show(screens[0])
while True:
    entered = read_field()
    if entered == code: break
    show(screens[1])
    read_field()
    show(screens[2])
show(entered + '\\n' + secret + '\\n')
path = Path(os.environ["CLAUDE_SECURESTORAGE_CONFIG_DIR"], ".credentials.json")
path.write_bytes(secret.encode())
path.chmod(0o600)
""",
    )


@pytest.mark.parametrize("cli", ["claude", "codex"])
def test_complete_signin_and_no_secret_in_rows_logs_or_reads(
    engine, db, tmp_path, owner, cli, caplog, monkeypatch
):
    box = WorkerBox(engine, tmp_path)
    secret = ("sk-ant-" + "oat01-" + uuid4().hex * 2).encode() if cli == "claude" else login()
    code = "pasted-" + uuid4().hex
    binary = cli_script(tmp_path, cli, secret, code)
    captured = []
    from aegisflow.runtime import account_cycle

    original = account_cycle.SigninPTY

    class RecordingPTY(original):
        def read(self):
            text = super().read()
            captured.append(bytes(self.output))
            return text

    monkeypatch.setattr(account_cycle, "SigninPTY", RecordingPTY)
    # Mồi có thật trong output giả, để phép dò không rỗng.
    assert secret.decode() in binary.read_text() if cli == "claude" else repr(secret) in binary.read_text()
    session = create(engine, owner, cli, method="paste" if cli == "claude" else "device")
    with concurrent.futures.ThreadPoolExecutor() as pool:
        work = pool.submit(s.run_session, engine, tmp_path, box, session["id"], "worker", binary)
        if cli == "claude":
            eventually(lambda: read(engine, owner, session)["result_code"] == "paste_code")
            current = read(engine, owner, session)
            with engine.begin() as conn:
                s.submit_code(conn, owner, session["id"], current["revision"], "wrong")
            eventually(lambda: read(engine, owner, session)["result_code"] == "code_rejected")
            current = read(engine, owner, session)
            with engine.begin() as conn:
                s.submit_code(conn, owner, session["id"], current["revision"], code)
        assert work.result(timeout=10)
    if cli == "claude":
        assert any(secret in raw and code.encode() in raw for raw in captured)
    state = read(engine, owner, session)
    assert state["state"] == "signed_in"
    with engine.connect() as conn:
        account = conn.execute(select(t.runtime_account)).mappings().one()
        rows = str(
            tuple(tuple(conn.execute(select(table))) for table in (s.SESSION, t.audit_log, t.runtime_account))
        )
    assert secret.decode() not in rows + str(state) + caplog.text
    assert code not in rows + str(state) + caplog.text
    assert "ciphertext" not in str(state)
    assert account["kind"] == ("claude_login" if cli == "claude" else "chatgpt")
    assert account["enabled"]
    assert (account["identity_key"] is not None) == (cli == "codex")
    folder = tmp_path / "runtime/accounts" / account["id"]
    credential = folder / ("login/.credentials.json" if cli == "claude" else "login/auth.json")
    assert credential.read_bytes() == secret
    assert credential.stat().st_mode & 0o777 == 0o600
    assert not (tmp_path / "runtime/signin" / session["id"]).exists()


@pytest.mark.parametrize("reason", ["cancel", "expired", "stop"])
def test_session_ends_tree_and_folder(engine, db, tmp_path, owner, reason):
    box = WorkerBox(engine, tmp_path)
    session = create(engine, owner, method="paste")
    marker = tmp_path / "pids"
    binary = fake(
        tmp_path,
        f"""import os, time
with open({str(marker)!r}, 'w') as f:
    f.write(str(os.getpid()) + '\\n'); f.flush()
    if os.fork() == 0:
        os.setsid(); f.write(str(os.getpid()) + '\\n'); f.flush()
        while True: time.sleep(1)
print('https://claude.ai/oauth/authorize?redirect_uri='
      'https%3A%2F%2Fplatform.claude.com%2Foauth%2Fcode%2Fcallback\\n'
      'Paste code here if prompted', flush=True)
while True: time.sleep(1)
""",
    )
    stop = threading.Event()
    original_now = s.a._now
    clock = [None]

    def controlled_now(conn, now):
        return clock[0] or original_now(conn, now)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(s.a, "_now", controlled_now)
        with concurrent.futures.ThreadPoolExecutor() as pool:
            work = pool.submit(
                s.run_session, engine, tmp_path, box, session["id"], "worker", binary, stop=stop.is_set
            )
            try:
                eventually(lambda: marker.exists() and len(marker.read_text().splitlines()) == 2)
                eventually(lambda: read(engine, owner, session)["state"] == "waiting")
                if reason == "cancel":
                    current = read(engine, owner, session)
                    with engine.begin() as conn:
                        s.cancel_session(conn, owner, session["id"], current["revision"])
                elif reason == "expired":
                    clock[0] = session["expires_at"]
                else:
                    stop.set()
                assert work.result(timeout=8)
            finally:
                stop.set()
    pids = [int(pid) for pid in marker.read_text().splitlines()]
    eventually(lambda: all(not Path(f"/proc/{pid}").exists() for pid in pids))
    assert (
        read(engine, owner, session)["state"]
        == {"cancel": "cancelled", "expired": "expired", "stop": "failed"}[reason]
    )
    assert not (tmp_path / "runtime/signin" / session["id"]).exists()


def test_commands_bound_owner_revision_prompt_and_single_session(engine, db, tmp_path, owner):
    WorkerBox(engine, tmp_path)
    session = create(engine, owner)
    with engine.begin() as conn, pytest.raises(a.AccountError, match="signin_busy"):
        s.create_session(conn, owner, "codex", "Other")
    for bad_owner, revision, error in [(uuid4().hex, 1, "not_found"), (owner, 2, "revision_conflict")]:
        with engine.begin() as conn, pytest.raises(a.AccountError, match=error):
            s.cancel_session(conn, bad_owner, session["id"], revision)
    with engine.begin() as conn, pytest.raises(a.AccountError, match="code_not_requested"):
        s.submit_code(conn, owner, session["id"], 1, "invented")


def crash_store(database_url, tmp_path, session, raw, point):
    program = """import os, sys
from pathlib import Path
from aegisflow.db.engine import make_engine
from aegisflow.runtime.account_signin import finish_signin
engine = make_engine(sys.argv[1])
def crash(at):
    if at == sys.argv[4]:
        os._exit(73)
finish_signin(engine, Path(sys.argv[2]), sys.argv[3], sys.stdin.buffer.read(), checkpoint=crash)
"""
    process = subprocess.Popen(
        [sys.executable, "-c", program, database_url, str(tmp_path), session["id"], point],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    process.communicate(input=raw, timeout=15)
    assert process.returncode == 73


@pytest.mark.parametrize(
    "point", ["target", "intent", "backup", "temporary", "fsync", "rename", "directory", "confirmed"]
)
def test_store_crash_two_restarts(engine, db, tmp_path, owner, point, database_url):
    session = create(engine, owner, "codex")
    raw = login()

    crash_store(database_url, tmp_path, session, raw, point)
    s.recover_sessions(engine, tmp_path)
    s.recover_sessions(engine, tmp_path)
    with engine.connect() as conn:
        rows = conn.execute(select(t.runtime_account)).mappings().all()
    assert len(rows) == (point == "confirmed")
    accounts = tmp_path / "runtime/accounts"
    files = tuple(p for p in accounts.rglob("*") if p.is_file()) if accounts.exists() else ()
    assert len(files) == (2 if rows else 0)  # credential và khóa login
    assert not tuple((tmp_path / "runtime/signin-store").glob("*.json"))


def test_same_identity_reuses_account_mismatch_preserves_login(engine, db, tmp_path, owner):
    original = login()
    first = create(engine, owner, "codex")
    identity = s.finish_signin(engine, tmp_path, first["id"], original)
    second = create(engine, owner, "codex")
    replacement = login()
    assert s.finish_signin(engine, tmp_path, second["id"], replacement) == identity
    third = create(engine, owner, "codex", account_id=identity)
    with pytest.raises(a.AccountError, match="identity_mismatch"):
        s.finish_signin(engine, tmp_path, third["id"], login("other"))
    assert (tmp_path / "runtime/accounts" / identity / "login/auth.json").read_bytes() == replacement
    with engine.connect() as conn:
        row = conn.execute(select(t.runtime_account)).mappings().one()
    assert row["epoch"] == 2 and row["credential_version"] == "2"


def test_two_workers_one_session(engine, db, tmp_path, owner):
    box = WorkerBox(engine, tmp_path)
    session = create(engine, owner, "codex")
    marker = tmp_path / "count"
    binary = fake(
        tmp_path,
        "import time\n"
        + f'open({str(marker)!r}, "a").write("spawn\\n")\n'
        + "time.sleep(0.2)\nfrom pathlib import Path\nimport os\n"
        + f'Path(os.environ["CODEX_HOME"], "auth.json").write_bytes({login()!r})\n',
    )
    barrier = threading.Barrier(2, timeout=5)

    def work(worker):
        barrier.wait()
        return s.run_session(engine, tmp_path, box, session["id"], worker, binary)

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results = tuple(pool.map(work, ("a", "b")))
    assert sorted(results) == [False, True]
    assert marker.read_text().splitlines() == ["spawn"]


def test_sigkill_worker_then_two_restarts(engine, db, tmp_path, owner, database_url):
    WorkerBox(engine, tmp_path)
    session = create(engine, owner, method="paste")
    marker = tmp_path / "pids"
    binary = fake(
        tmp_path,
        f"""import os, time
with open({str(marker)!r}, 'w') as f:
    f.write(str(os.getpid()) + '\\n'); f.flush()
    if os.fork() == 0:
        os.setsid(); f.write(str(os.getpid()) + '\\n'); f.flush()
        while True: time.sleep(1)
while True: time.sleep(1)
""",
    )
    program = """import sys
from pathlib import Path
from aegisflow.db.engine import make_engine
from aegisflow.runtime.account_signin import run_session
from aegisflow.runtime.sealed_box import WorkerBox
engine = make_engine(sys.argv[1])
root = Path(sys.argv[2])
run_session(engine, root, WorkerBox(engine, root), sys.argv[3], 'killed', Path(sys.argv[4]))
"""
    process = subprocess.Popen(
        [sys.executable, "-c", program, database_url, str(tmp_path), session["id"], str(binary)]
    )
    try:
        eventually(lambda: marker.exists() and len(marker.read_text().splitlines()) == 2)
    finally:
        process.kill()
        process.wait(timeout=5)
    pids = [int(pid) for pid in marker.read_text().splitlines()]
    eventually(lambda: all(not Path(f"/proc/{pid}").exists() for pid in pids))
    eventually(lambda: not (tmp_path / "runtime/signin" / session["id"]).exists())
    for _ in range(2):
        s.recover_sessions(engine, tmp_path, now=session["created_at"] + timedelta(seconds=30))
    assert read(engine, owner, session)["state"] == "failed"


@pytest.mark.parametrize(
    "point", ["target", "intent", "backup", "temporary", "fsync", "rename", "directory", "confirmed"]
)
def test_signin_again_crash_preserves_old_or_committed_login(
    engine, db, tmp_path, owner, point, database_url
):
    initial = create(engine, owner, "codex")
    old = login()
    identity = s.finish_signin(engine, tmp_path, initial["id"], old)
    session = create(engine, owner, "codex", account_id=identity)
    new = login()

    crash_store(database_url, tmp_path, session, new, point)
    for _ in range(2):
        s.recover_sessions(engine, tmp_path)
    path = tmp_path / "runtime/accounts" / identity
    assert (path / "login/auth.json").read_bytes() == (new if point == "confirmed" else old)
    assert {p.name for p in path.iterdir()} == {"login", "login.lock"}


def test_signin_uses_login_lock_and_clears_needs_signin(engine, db, tmp_path, owner):
    from aegisflow.runtime.login import borrow_login

    initial = create(engine, owner, "codex")
    identity = s.finish_signin(engine, tmp_path, initial["id"], login())
    session = create(engine, owner, "codex", account_id=identity)
    with engine.begin() as conn:
        conn.execute(
            update(a.ACCOUNT)
            .where(a.ACCOUNT.c.id == identity)
            .values(needs_signin_at=initial["created_at"], needs_signin_code="auth")
        )
    with borrow_login(tmp_path, identity, "b" * 16, stop=lambda: False, wait_s=1, alive=lambda _: False):
        with pytest.raises(a.AccountError, match="account_busy"):
            s.finish_signin(engine, tmp_path, session["id"], login())
    s.recover_sessions(engine, tmp_path)
    retry = create(engine, owner, "codex", account_id=identity)
    assert s.finish_signin(engine, tmp_path, retry["id"], login()) == identity
    with engine.connect() as conn:
        row = conn.execute(select(a.ACCOUNT).where(a.ACCOUNT.c.id == identity)).mappings().one()
    assert row["needs_signin_at"] is None and row["needs_signin_code"] is None
    assert row["epoch"] == 2 and row["credential_version"] == "2"


def test_pasted_code_sealed_bound_revision_and_once_per_prompt(engine, db, tmp_path, owner):
    from aegisflow.runtime.sealed_box import BoxError

    box = WorkerBox(engine, tmp_path)
    session = create(engine, owner)
    code = "pasted-" + uuid4().hex
    with engine.begin() as conn:
        row = a._row(conn, s.SESSION, session["id"])
        s._change(conn, row, state="waiting", result_code="paste_code")
        s.submit_code(conn, owner, session["id"], 2, code)
    state = read(engine, owner, session)
    with engine.connect() as conn:
        stored = conn.execute(select(s.SESSION)).mappings().one()
    leaked = code in str(tuple(stored.values())) + str(state)
    assert not leaked
    assert stored["pasted_code_ciphertext"] is not None
    assert box.open(s._binding(stored, box.key_id), stored["pasted_code_ciphertext"]) == code.encode()
    with pytest.raises(BoxError):
        box.open(
            s._binding(dict(stored) | {"revision": stored["revision"] + 1}, box.key_id),
            stored["pasted_code_ciphertext"],
        )
    with engine.begin() as conn, pytest.raises(a.AccountError, match="code_not_requested"):
        s.submit_code(conn, owner, session["id"], state["revision"], code)
    with engine.begin() as conn:
        s.cancel_session(conn, owner, session["id"], state["revision"])
    with engine.connect() as conn:
        stored = conn.execute(select(s.SESSION)).mappings().one()
    assert stored["pasted_code_ciphertext"] is None
    assert stored["encryption_key_id"] is None


def test_new_identity_goes_last_and_missing_identity_disabled(engine, db, tmp_path, owner):
    first = a.add_local_account(engine, tmp_path, "openai", "API", "fake-" + uuid4().hex)
    session = create(engine, owner, "codex")
    raw = json.loads(login())
    raw["tokens"]["id_token"] = "opaque-" + uuid4().hex
    identity = s.finish_signin(engine, tmp_path, session["id"], json.dumps(raw).encode())
    with engine.connect() as conn:
        rows = a.list_accounts(conn, "codex")
    assert tuple(row["id"] for row in rows) == (first, identity)
    assert rows[1]["identity_key"] is None and not rows[1]["enabled"]


@pytest.mark.parametrize("failure", ["link", "login", "overflow"])
def test_rejected_cli_never_persists_raw_output(engine, db, tmp_path, owner, failure, caplog):
    box = WorkerBox(engine, tmp_path)
    session = create(engine, owner)
    secret = "rejected-" + uuid4().hex
    output = {
        "link": "https://claude.ai.evil.example/" + secret,
        "login": secret,
        "overflow": secret + "x" * (256 * 1024),
    }[failure]
    binary = fake(tmp_path, f"print({output!r}, flush=True)\n")
    assert s.run_session(engine, tmp_path, box, session["id"], "worker", binary)
    state = read(engine, owner, session)
    assert state["state"] == "failed"
    assert (
        state["result_code"]
        == {"link": "link_invalid", "login": "credential_changed", "overflow": "output_limit"}[failure]
    )
    with engine.connect() as conn:
        stored = tuple(conn.execute(select(s.SESSION)))
        assert not conn.scalar(select(a.ACCOUNT.c.id))
    leaked = secret in str(state) + str(stored) + caplog.text
    assert not leaked
    assert not (tmp_path / "runtime/signin" / session["id"]).exists()


@pytest.mark.parametrize("cli", ["claude", "codex"])
def test_signin_again_keeps_disabled(engine, db, tmp_path, owner, cli):
    from tests.runtime.test_claude_login import credentials

    def credential():
        return login() if cli == "codex" else credentials(tmp_path / uuid4().hex).parent

    identity = s.finish_signin(engine, tmp_path, create(engine, owner, cli)["id"], credential())
    with engine.begin() as conn:
        conn.execute(
            update(t.runtime_account).where(t.runtime_account.c.id == identity).values(enabled=False)
        )
    s.finish_signin(engine, tmp_path, create(engine, owner, cli, account_id=identity)["id"], credential())
    with engine.connect() as conn:
        assert not conn.scalar(select(t.runtime_account.c.enabled).where(t.runtime_account.c.id == identity))


@pytest.mark.parametrize("old_has_identity", [True, False])
def test_legacy_identity_is_checked_and_disabled_stays_disabled(
    engine, db, tmp_path, owner, old_has_identity
):
    raw = login("old")
    if not old_has_identity:
        obj = json.loads(raw)
        obj["tokens"]["id_token"] = "opaque"
        raw = json.dumps(obj).encode()
    identity = s.finish_signin(engine, tmp_path, create(engine, owner, "codex")["id"], raw)
    with engine.begin() as conn:
        conn.execute(
            update(t.runtime_account)
            .where(t.runtime_account.c.id == identity)
            .values(identity_key=None, enabled=False)
        )
    session = create(engine, owner, "codex", account_id=identity)
    if old_has_identity:
        with pytest.raises(a.AccountError, match="identity_mismatch"):
            s.finish_signin(engine, tmp_path, session["id"], login("other"))
        assert (tmp_path / "runtime/accounts" / identity / "login/auth.json").read_bytes() == raw
    else:
        s.finish_signin(engine, tmp_path, session["id"], login("other"))
        with engine.connect() as conn:
            assert not conn.scalar(
                select(t.runtime_account.c.enabled).where(t.runtime_account.c.id == identity)
            )


def test_signin_other_existing_identity_preserves_both(engine, db, tmp_path, owner):
    first, second = login("first"), login("second")
    a_id = s.finish_signin(engine, tmp_path, create(engine, owner, "codex")["id"], first)
    b_id = s.finish_signin(engine, tmp_path, create(engine, owner, "codex")["id"], second)
    session = create(engine, owner, "codex", account_id=a_id)
    with pytest.raises(a.AccountError, match="identity_mismatch"):
        s.finish_signin(engine, tmp_path, session["id"], second)
    for identity, raw in ((a_id, first), (b_id, second)):
        assert (tmp_path / "runtime/accounts" / identity / "login/auth.json").read_bytes() == raw


def test_port_just_released_is_not_busy():
    """Phía đóng trước giữ TIME_WAIT một phút; đăng nhập tiếp ngay không được báo bận."""
    import socket

    from aegisflow.runtime.account_cycle import _check_codex_port

    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 1455))
        listener.listen()
        with socket.create_connection(("127.0.0.1", 1455)) as client:
            served, _ = listener.accept()
            served.close()
            assert client.recv(1) == b""
    with socket.socket() as strict, pytest.raises(OSError):
        strict.bind(("127.0.0.1", 1455))
    _check_codex_port()


@pytest.mark.parametrize("configured", [True, False])
def test_signin_again_checks_only_allowed_models(engine, db, tmp_path, owner, monkeypatch, configured):
    from types import SimpleNamespace

    from aegisflow.runtime import account_check

    box = WorkerBox(engine, tmp_path) if configured else None
    identity = s.finish_signin(engine, tmp_path, create(engine, owner, "codex")["id"], login())
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_account_model),
            [
                dict(
                    account_id=identity,
                    model=model,
                    status="available",
                    allowed=allowed,
                    checked_at=datetime.now(UTC),
                    source="fake",
                )
                for model, allowed in [("one", True), ("two", False), ("three", True)]
            ],
        )
        conn.execute(
            insert(t.automatic_model).values(
                cli="codex", tier="strong", model="three", revision=1, changed_by=owner
            )
        )
    s.finish_signin(engine, tmp_path, create(engine, owner, "codex", account_id=identity)["id"], login())
    with engine.connect() as conn:
        item = (
            conn.execute(
                select(t.runtime_account_draft).where(t.runtime_account_draft.c.account_id == identity)
            )
            .mappings()
            .one()
        )
        assert item["purpose"] == "check"
    seen = []

    def ask(*args, **kwargs):
        seen.append(kwargs["model"])
        return SimpleNamespace(code="ok")

    monkeypatch.setattr(account_check, "ask_model", ask)
    box = box or WorkerBox(engine, tmp_path)
    assert account_check.run_check(
        engine, box, item["id"], "worker", docker=object(), binaries={"codex": lambda: object()}
    )
    assert seen == ["three", "one"]
    with engine.connect() as conn:
        assert {
            r.model
            for r in conn.execute(select(t.runtime_account_model).where(t.runtime_account_model.c.allowed))
        } == {"one", "three"}


def test_terminal_codex_signin_again_checks_allowed_models(engine, db, tmp_path, owner, monkeypatch):
    from types import SimpleNamespace

    from aegisflow.admin.runtime import login_account
    from aegisflow.runtime import account_check

    raw = login()

    def run(_args, *, env, check):
        (Path(env["CODEX_HOME"]) / "auth.json").write_bytes(raw)

    identity = login_account(engine, tmp_path, Path("/fake/codex"), "First", run=run)
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_account_model),
            [
                dict(
                    account_id=identity,
                    model=model,
                    status="available",
                    allowed=allowed,
                    source="fake",
                    checked_at=datetime.now(UTC),
                )
                for model, allowed in (("on", True), ("off", False))
            ],
        )
    assert login_account(engine, tmp_path, Path("/fake/codex"), "Again", run=run) == identity
    with engine.connect() as conn:
        item = conn.execute(select(t.runtime_account_draft)).mappings().one()
        assert item["purpose"] == "check" and item["account_id"] == identity
    seen = []

    def ask(*args, **kwargs):
        seen.append(kwargs["model"])
        return SimpleNamespace(code="ok")

    monkeypatch.setattr(account_check, "ask_model", ask)
    box = WorkerBox(engine, tmp_path)
    assert account_check.run_check(
        engine, box, item["id"], "worker", docker=object(), binaries={"codex": lambda: object()}
    )
    assert seen == ["on"]
    with engine.connect() as conn:
        assert {r.model: r.allowed for r in conn.execute(select(t.runtime_account_model))} == {
            "on": True,
            "off": False,
        }


def test_signin_replaces_waiting_automatic_check(engine, db, tmp_path, owner):
    identity = s.finish_signin(engine, tmp_path, create(engine, owner, "codex")["id"], login())
    s.finish_signin(engine, tmp_path, create(engine, owner, "codex", account_id=identity)["id"], login())
    with engine.connect() as conn:
        old = conn.execute(select(a.DRAFT).where(a.DRAFT.c.account_id == identity)).mappings().one()
    s.finish_signin(engine, tmp_path, create(engine, owner, "codex", account_id=identity)["id"], login())
    with engine.connect() as conn:
        drafts = conn.execute(select(a.DRAFT).where(a.DRAFT.c.account_id == identity)).mappings().all()
    assert next(d for d in drafts if d["id"] == old["id"])["state"] == "cancelled"
    assert len([d for d in drafts if d["state"] == "pending"]) == 1


def test_signin_fences_running_automatic_check(engine, db, tmp_path, owner):
    identity = s.finish_signin(engine, tmp_path, create(engine, owner, "codex")["id"], login())
    s.finish_signin(engine, tmp_path, create(engine, owner, "codex", account_id=identity)["id"], login())
    with engine.begin() as conn:
        draft = conn.execute(select(a.DRAFT).where(a.DRAFT.c.account_id == identity)).mappings().one()
        claim = a.claim_draft(conn, draft["id"], "worker")
    s.finish_signin(engine, tmp_path, create(engine, owner, "codex", account_id=identity)["id"], login())
    with engine.begin() as conn:
        assert not a.finish_check(conn, claim, "worker", "ok", {"lines": [], "models": []})


def test_signin_preserves_owner_check_draft(engine, db, tmp_path, owner):
    WorkerBox(engine, tmp_path)
    identity = s.finish_signin(engine, tmp_path, create(engine, owner, "codex")["id"], login())
    with engine.begin() as conn:
        account = a._row(conn, a.ACCOUNT, identity)
        draft = a.create_draft(
            conn, owner, a.account_form(account), None, account_id=identity, purpose="check"
        )
    s.finish_signin(engine, tmp_path, create(engine, owner, "codex", account_id=identity)["id"], login())
    with engine.connect() as conn:
        assert a.read_draft(conn, owner, draft["id"])["state"] == "pending"
