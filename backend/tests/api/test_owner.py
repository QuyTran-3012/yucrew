import getpass
import os
import pty
import secrets
import select as io_select
import stat
import subprocess
import sys
import time
from pathlib import Path

import psycopg
import pytest
from argon2 import PasswordHasher
from sqlalchemy import event, func, select

from aegisflow.admin import cli
from aegisflow.db import tables
from aegisflow.db.engine import make_engine

ORIGIN = "https://console.yucrew.localhost:8443"
FIRST_PROMPT, SECOND_PROMPT = b"New owner password: ", b"Repeat password: "


@pytest.fixture
def environment(database_url, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("YUCREW_DATABASE_URL", database_url)
    monkeypatch.setenv("YUCREW_DATA_DIR", str(tmp_path))


@pytest.fixture
def typed(monkeypatch):
    """Thay getpass: mỗi lần hỏi trả lời mục kế tiếp; hỏi quá thì lỗi."""

    def answer(*answers: str) -> list[str]:
        queue, prompts = list(answers), []

        def fake(prompt="Password: ", stream=None):
            prompts.append(prompt)
            return queue.pop(0)

        monkeypatch.setattr(getpass, "getpass", fake)
        return prompts

    return answer


def run(command: str, path: Path) -> int:
    try:
        return cli.main([command, "--recovery-file", str(path)])
    except SystemExit as error:
        return int(error.code or 0)


def state(db):
    db.rollback()
    return tuple(
        db.execute(select(table).order_by(*table.primary_key.columns or table.columns)).all()
        for table in (tables.actor, tables.owner_credential, tables.session, tables.audit_log)
    )


def init(db, typed, path: Path, password: str) -> None:
    typed(password, password)
    assert run("owner-init", path) == 0


@pytest.mark.production_argon2
def test_owner_init_creates_owner_and_private_recovery_file(
    environment, db, typed, password, tmp_path, capsys
):
    path = tmp_path / "recovery"
    previous = os.umask(0)
    try:
        init(db, typed, path, password)
    finally:
        os.umask(previous)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    code = path.read_text().strip()
    assert len(code) >= 43
    actors, [credential], _, [audit] = state(db)
    assert [actor.kind for actor in actors] == ["owner"]
    assert credential.password_hash.startswith("$argon2")
    assert credential.recovery_hash.startswith("$argon2")
    assert PasswordHasher().verify(credential.password_hash, password)
    assert PasswordHasher().verify(credential.recovery_hash, code)
    for hashed in (credential.password_hash, credential.recovery_hash):
        assert not PasswordHasher().check_needs_rehash(hashed)  # tham số thật, không phải bản rẻ của test
    assert (audit.action, audit.actor_id) == ("owner.init", actors[0].id)
    output = "".join(capsys.readouterr())
    assert code not in output and password not in output


def test_second_owner_init_exits_3_without_prompting(environment, db, typed, password, tmp_path):
    init(db, typed, tmp_path / "recovery", password)
    before = state(db)
    prompts = typed()
    assert run("owner-init", tmp_path / "other") == 3
    assert prompts == [] and not (tmp_path / "other").exists()
    assert state(db) == before


def test_owner_init_refuses_an_existing_recovery_file(environment, db, typed, tmp_path):
    path = tmp_path / "recovery"
    path.write_text("keep")
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "target")
    prompts = typed()
    assert run("owner-init", path) == 2
    assert run("owner-init", link) == 2
    assert run("owner-init", tmp_path / "missing-directory" / "recovery") == 2
    assert prompts == [] and path.read_text() == "keep" and not (tmp_path / "target").exists()
    assert state(db)[1] == []


@pytest.mark.parametrize("answers", [("short-11-ch", "short-11-ch"), ("twelve-chars", "twelve-charz")])
def test_owner_init_rejects_short_or_mismatched_password(environment, db, typed, tmp_path, answers):
    typed(*answers)
    assert run("owner-init", tmp_path / "recovery") == 2
    assert not (tmp_path / "recovery").exists()
    assert state(db)[1] == []


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["owner-init"],
        ["owner-init", "--password", "x" * 12, "--recovery-file", "unused"],
        ["owner-init", "x" * 12, "--recovery-file", "unused"],
        ["owner-recover", "--recovery-code", "x", "--recovery-file", "unused"],
    ],
)
def test_bad_arguments_exit_2(environment, argv):
    with pytest.raises(SystemExit) as caught:
        cli.main(argv)
    assert caught.value.code == 2


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("YUCREW_DATABASE_URL", None),
        ("YUCREW_DATA_DIR", None),
        ("YUCREW_BIND_PORT", "port-"),
        ("YUCREW_BIND_HOST", "host-"),
        ("YUCREW_CONSOLE_ORIGIN", "origin-"),
    ],
)
def test_bad_settings_exit_2_and_name_the_setting_only(
    environment, monkeypatch, tmp_path, capsys, variable, value
):
    secret = secrets.token_hex(8)
    if value is None:
        monkeypatch.delenv(variable)
    else:
        monkeypatch.setenv(variable, value + secret)
    assert run("owner-init", tmp_path / "recovery") == 2
    output = "".join(capsys.readouterr())
    assert variable in output and secret not in output


def test_unknown_commit_outcome_keeps_the_recovery_file_and_says_so(
    environment, db, database_url, typed, password, tmp_path, monkeypatch, capsys
):
    def engine_that_loses_the_commit_reply(url):
        engine = make_engine(url)
        commit = engine.dialect.do_commit

        def lost(connection):
            commit(connection)
            raise psycopg.OperationalError("connection lost")

        monkeypatch.setattr(engine.dialect, "do_commit", lost)
        return engine

    path = tmp_path / "recovery"
    typed(password, password)
    with monkeypatch.context() as patch:
        patch.setattr(cli, "make_engine", engine_that_loses_the_commit_reply)
        assert run("owner-init", path) == 1
    output = "".join(capsys.readouterr())
    for expected in ("unknown", f"keep {path}", "new --recovery-file path", "exit 3"):
        assert expected in output, output
    assert path.read_text().strip() not in output and password not in output
    typed()
    assert run("owner-init", tmp_path / "second") == 3


def test_recovery_file_directory_is_synced_before_the_transaction(
    environment, db, typed, password, tmp_path, monkeypatch
):
    events = []
    real_fsync = os.fsync

    def fsync(descriptor):
        is_directory = stat.S_ISDIR(os.fstat(descriptor).st_mode)
        events.append("directory" if is_directory else "file")
        real_fsync(descriptor)

    def engine_that_records(url):
        engine = make_engine(url)

        @event.listens_for(engine, "before_cursor_execute")
        def record(conn, cursor, statement, *args):
            if statement.startswith("LOCK TABLE"):
                events.append("transaction")

        return engine

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(cli, "make_engine", engine_that_records)
    init(db, typed, tmp_path / "recovery", password)
    assert events == ["file", "directory", "transaction"]


def test_owner_init_reads_password_from_hidden_prompt_only(environment, db, typed, password, tmp_path):
    prompts = typed(password, password)
    assert run("owner-init", tmp_path / "recovery") == 0
    assert prompts == [FIRST_PROMPT.decode(), SECOND_PROMPT.decode()]


def test_owner_init_refuses_a_prompt_that_would_echo(environment, db, monkeypatch, tmp_path):
    def echoing(prompt="Password: ", stream=None):
        import warnings

        warnings.warn("Can not control echo on the terminal.", getpass.GetPassWarning, stacklevel=2)
        return "typed-in-the-clear"

    monkeypatch.setattr(getpass, "getpass", echoing)
    assert run("owner-init", tmp_path / "recovery") == 2
    assert state(db)[1] == []


class Terminal:
    """Tiến trình CLI thật với pty làm stdin/stdout/stderr."""

    def __init__(self, database_url: str, data_dir: Path, path: Path) -> None:
        self.master, slave = pty.openpty()
        self.output = b""
        self.process = subprocess.Popen(
            [sys.executable, "-m", "aegisflow.admin.cli", "owner-init", "--recovery-file", str(path)],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            start_new_session=True,  # không có /dev/tty của pytest: getpass dùng stdin (pty)
            env=os.environ | {"YUCREW_DATABASE_URL": database_url, "YUCREW_DATA_DIR": str(data_dir)},
        )
        os.close(slave)

    def read_until(self, marker: bytes) -> None:
        deadline = time.monotonic() + 30
        while marker not in self.output:
            assert time.monotonic() < deadline, self.output
            if io_select.select([self.master], [], [], 1)[0]:
                self.output += os.read(self.master, 1024)

    def type(self, line: str) -> None:
        os.write(self.master, f"{line}\n".encode())

    def finish(self) -> int:
        while True:
            try:
                chunk = os.read(self.master, 1024)
            except OSError:  # đầu kia đã đóng
                break
            if not chunk:
                break
            self.output += chunk
        os.close(self.master)
        return self.process.wait(timeout=30)


def test_two_owner_init_processes_create_one_owner(engine, db, database_url, tmp_path):
    password = secrets.token_urlsafe(18)
    paths = [tmp_path / "first", tmp_path / "second"]
    terminals = [Terminal(database_url, tmp_path, path) for path in paths]
    try:
        # Cả hai qua bước kiểm "đã có chủ" rồi mới cho chạy tiếp cùng lúc.
        for terminal in terminals:
            terminal.read_until(FIRST_PROMPT)
            terminal.type(password)
            terminal.read_until(SECOND_PROMPT)
        for terminal in terminals:
            terminal.type(password)
        codes = [terminal.finish() for terminal in terminals]
    finally:
        for terminal in terminals:
            if terminal.process.poll() is None:
                terminal.process.kill()
    assert sorted(codes) == [0, 3], [terminal.output for terminal in terminals]
    assert [path.exists() for path in paths] == [code == 0 for code in codes]
    assert db.scalar(select(func.count()).select_from(tables.owner_credential)) == 1
    assert db.scalar(select(func.count()).select_from(tables.actor)) == 1
    for terminal in terminals:
        assert password.encode() not in terminal.output  # không echo


def test_recover_revokes_every_session_and_writes_audit(
    environment, db, typed, password, client, tmp_path, capsys
):
    path = tmp_path / "recovery"
    init(db, typed, path, password)
    for _ in range(2):
        client.cookies.clear()
        response = client.post("/api/v1/session", json={"password": password}, headers={"Origin": ORIGIN})
        assert response.status_code == 200
    code = path.read_text()
    new_password = secrets.token_urlsafe(18)
    typed(new_password, new_password)
    assert run("owner-recover", path) == 0
    assert client.get("/api/v1/session").status_code == 401
    actors, [credential], sessions, audits = state(db)
    assert len(sessions) == 2 and all(row.revoked_at is not None for row in sessions)
    assert PasswordHasher().verify(credential.password_hash, new_password)
    assert path.read_text() == code
    assert (audits[-1].action, audits[-1].actor_id, audits[-1].detail) == (
        "owner.recover",
        actors[0].id,
        {"sessions_revoked": 2},
    )
    output = "".join(capsys.readouterr())
    assert new_password not in output and code.strip() not in output
    for attempt, expected in ((password, 401), (new_password, 200)):
        response = client.post("/api/v1/session", json={"password": attempt}, headers={"Origin": ORIGIN})
        assert response.status_code == expected


@pytest.mark.parametrize("material", [None, b"", b"not-the-code", b"\xff\xfe"])
def test_recover_with_wrong_or_missing_material_changes_nothing(
    environment, db, typed, password, client, tmp_path, material
):
    init(db, typed, tmp_path / "recovery", password)
    client.post("/api/v1/session", json={"password": password}, headers={"Origin": ORIGIN})
    before = state(db)
    wrong = tmp_path / "wrong"
    if material is not None:
        wrong.write_bytes(material)
    prompts = typed()
    assert run("owner-recover", wrong) == 4
    assert prompts == []
    assert state(db) == before
    assert client.get("/api/v1/session").status_code == 200


def test_recover_without_an_owner_exits_4(environment, db, typed, tmp_path):
    path = tmp_path / "recovery"
    path.write_text(secrets.token_urlsafe(32))
    typed()
    assert run("owner-recover", path) == 4


def test_database_errors_exit_1_without_the_url(monkeypatch, tmp_path, capsys, typed):
    secret = secrets.token_hex(8)
    monkeypatch.setenv("YUCREW_DATABASE_URL", f"postgresql+psycopg://u:{secret}@127.0.0.1:1/x")
    monkeypatch.setenv("YUCREW_DATA_DIR", str(tmp_path))
    typed()
    assert run("owner-init", tmp_path / "recovery") == 1
    output = "".join(capsys.readouterr())
    assert secret not in output and "OperationalError" in output
