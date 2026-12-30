import contextlib
import os
import subprocess
import sys
from uuid import uuid4

import pytest
from sqlalchemy import insert, select

from aegisflow.db import tables as t
from aegisflow.runtime import account_check, accounts
from aegisflow.runtime.account_cycle import AccountCycle
from aegisflow.testing import worker
from tests.api.conftest import *  # noqa: F403


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+psycopg://localhost/not_test",
        "postgresql+psycopg://192.0.2.1/aegisflow_test",
        "postgresql+psycopg://localhost/aegisflow_test?dbname=other",
    ],
)
def test_worker_rejects_foreign_database(url):
    result = subprocess.run(
        [sys.executable, "-m", "aegisflow.testing.worker", "--loop"],
        env=os.environ | {"YUCREW_TEST_DATABASE_URL": url},
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 2
    assert result.stdout.strip() == b"invalid_test_database"


@pytest.mark.parametrize(
    ("suffix", "strong", "expected"),
    [
        ("good", "strong-model", "ok"),
        ("bad", "strong-model", "key"),
        ("quota", "strong-model", "quota"),
        ("good", "no-access", "ok"),
    ],
)
def test_fake_provider_cycle(engine, db, tmp_path, suffix, strong, expected):
    cycle = AccountCycle(engine, tmp_path)
    cycle()
    owner = uuid4().hex
    original = account_check.run_check
    with worker.provider_checks(tmp_path):
        with engine.begin() as conn:
            conn.execute(insert(t.actor).values(id=owner, kind="owner", name="Owner"))
            item = accounts.create_draft(
                conn,
                owner,
                accounts.AccountForm(
                    provider="openai",
                    kind="api_key",
                    label="Test",
                    models=("light-model", strong),
                ),
                "test-" + "key-" + suffix + "-" + uuid4().hex,
            )
        assert cycle()
        with engine.begin() as conn:
            checked = accounts.read_draft(conn, owner, item["id"])
            assert checked["result_code"] == expected
            if expected == "ok":
                accounts.save_draft(conn, owner, item["id"], checked["revision"], checked["fingerprint"])
        if expected == "ok":
            assert cycle()
            with engine.connect() as conn:
                assert conn.scalar(select(t.runtime_account.c.status)) == "active"
    assert account_check.run_check is original


def test_loopback_refused_after_provider(tmp_path):
    import io
    import socket

    from aegisflow.runtime.provider_egress import Egress, EgressError, Origin

    with worker.provider_checks(tmp_path):
        pass
    client = Egress(
        Origin("https://models.example.com/v1"),
        "fake-" + uuid4().hex,
        "bearer",
        (("GET", "/v1/models"),),
        resolver=lambda *_a, **_kw: socket.getaddrinfo("127.0.0.1", 443, type=socket.SOCK_STREAM),
    )
    with pytest.raises(EgressError) as error:
        client.request("GET", "/v1/models", body=io.BytesIO(), length=0)
    assert error.value.code == "address_refused"


def test_main_delegates_and_restores(monkeypatch, tmp_path):
    original = account_check.run_check
    monkeypatch.setenv("YUCREW_CLAUDE_PATH", "previous")
    monkeypatch.delenv("YUCREW_CODEX_PATH", raising=False)
    monkeypatch.setenv("YUCREW_TEST_DATABASE_URL", "postgresql+psycopg://localhost/aegisflow_test")
    monkeypatch.setenv("YUCREW_DATA_DIR", str(tmp_path))

    def run():
        assert account_check.run_check is not original
        assert all(os.path.isfile(os.environ[f"YUCREW_{cli}_PATH"]) for cli in ("CLAUDE", "CODEX"))
        assert os.environ["YUCREW_EXECUTION"] == "simulated"
        assert os.environ["YUCREW_CODEX_MODEL_STRONG"] == "strong-model"
        assert os.environ["YUCREW_DATABASE_URL"] == os.environ["YUCREW_TEST_DATABASE_URL"]
        assert os.environ["YUCREW_DATA_DIR"] == str(tmp_path)
        return 7

    monkeypatch.setattr(worker.worker, "main", run)
    assert worker.main() == 7
    assert account_check.run_check is original
    assert os.environ["YUCREW_CLAUDE_PATH"] == "previous"
    assert "YUCREW_CODEX_PATH" not in os.environ


def test_fake_signin_screens_and_modes(tmp_path):
    import json
    from pathlib import Path

    from aegisflow.testing.signin import CLAUDE_SCREENS, fake_clis

    expected = json.loads((Path(__file__).parent / "claude_signin_screen.json").read_text())
    assert list(CLAUDE_SCREENS) == expected
    paths = fake_clis(tmp_path)
    assert set(paths) == {"claude", "codex"}
    for path in paths.values():
        assert path.stat().st_mode & 0o777 == 0o700
        assert path.read_text().splitlines()[0] == "#!" + sys.executable


@pytest.mark.parametrize("cli", ["claude", "codex"])
def test_fake_signin_cycle(engine, db, tmp_path, cli):
    import concurrent.futures

    from aegisflow.runtime import account_signin as signin
    from aegisflow.runtime.account_cycle import SigninCycle
    from aegisflow.testing.signin import fake_clis
    from tests.runtime.test_signin_pty import eventually

    paths = fake_clis(tmp_path)
    owner = uuid4().hex
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id=owner, kind="owner", name="Owner"))
        session = signin.create_session(
            conn, owner, cli, "Test", method="paste" if cli == "claude" else "device"
        )
    cycle = SigninCycle(engine, tmp_path, paths["claude"], paths["codex"])

    def state():
        with engine.connect() as conn:
            return signin.read_session(conn, owner, session["id"])

    with concurrent.futures.ThreadPoolExecutor() as pool:
        task = pool.submit(cycle, lambda: False)
        if cli == "claude":
            eventually(lambda: state()["result_code"] == "paste_code")
            with engine.begin() as conn:
                signin.submit_code(conn, owner, session["id"], state()["revision"], "wrong")
            eventually(lambda: state()["result_code"] == "code_rejected")
            with engine.begin() as conn:
                signin.submit_code(conn, owner, session["id"], state()["revision"], "test-code-ok")
        assert task.result(timeout=12)
    assert state()["state"] == "signed_in"
    with engine.connect() as conn:
        account = conn.execute(select(t.runtime_account)).mappings().one()
    assert account["status"] == "active" and account["enabled"]
    credential = (
        tmp_path
        / "runtime/accounts"
        / account["id"]
        / ("login/.credentials.json" if cli == "claude" else "login/auth.json")
    )
    assert credential.stat().st_mode & 0o777 == 0o600


def test_worker_loop_sigterm_cleans_children(engine, db, tmp_path, database_url):
    import signal
    from pathlib import Path

    from aegisflow.runtime import account_signin as signin
    from tests.runtime.test_signin_pty import eventually

    owner = uuid4().hex
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id=owner, kind="owner", name="Owner"))
        session = signin.create_session(conn, owner, "claude", "Test", method="paste")
    env = os.environ | {"YUCREW_TEST_DATABASE_URL": database_url, "YUCREW_DATA_DIR": str(tmp_path)}
    proc = subprocess.Popen([sys.executable, "-m", "aegisflow.testing.worker", "--loop"], env=env)
    tasks = Path(f"/proc/{proc.pid}/task")
    try:

        def ready():
            assert proc.poll() is None
            with engine.connect() as conn:
                return (
                    conn.scalar(
                        select(t.worker_heartbeat.c.worker_id).where(
                            t.worker_heartbeat.c.worker_id.contains(f"-{proc.pid}-")
                        )
                    )
                    is not None
                )

        eventually(ready, 45)  # máy bận: riêng việc nạp mã đã mất gần 10 giây

        def waiting():
            with engine.connect() as conn:
                return signin.read_session(conn, owner, session["id"])["result_code"] == "paste_code"

        eventually(waiting)
        child_ids = []
        for path in tasks.glob("*/children"):
            # Luồng vừa kết thúc thì mục của nó biến mất giữa lúc liệt kê và lúc đọc.
            with contextlib.suppress(FileNotFoundError, ProcessLookupError):
                child_ids += path.read_text().split()
        assert child_ids
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=10) == 0
        eventually(lambda: all(not Path(f"/proc/{pid}").exists() for pid in child_ids))
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_fake_codex_lists_models_without_signin_or_prompt(tmp_path):
    import json

    from aegisflow.testing.signin import fake_clis

    binary = fake_clis(tmp_path)["codex"]
    result = subprocess.run(
        [str(binary), "debug", "models"],
        input=b"",
        capture_output=True,
        timeout=5,
        check=True,
        env={"CODEX_HOME": str(tmp_path)},
    )
    assert [item["slug"] for item in json.loads(result.stdout)["models"]] == [
        "light-model",
        "strong-model",
        "no-access",
    ]
    assert not (tmp_path / "auth.json").exists()
