import builtins
import io
import os
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest
from sqlalchemy import select

from aegisflow.admin.owner import OwnerError
from aegisflow.admin.runtime import login_account
from aegisflow.db import tables as t
from aegisflow.runtime import accounts as a
from aegisflow.runtime.claude_driver import ClaudeDriver
from aegisflow.runtime.cli_adapter import credential_for
from aegisflow.runtime.login import LoginRejected, borrow_login
from tests.api.conftest import *  # noqa: F403


def credentials(root):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = root / ".credentials.json"
    path.write_bytes(uuid4().hex.encode())
    path.chmod(0o600)
    return path


def test_kind_and_metadata_without_open(tmp_path, monkeypatch):
    identity = uuid4().hex
    account = tmp_path / "runtime/accounts" / identity
    path = credentials(account / "login")
    account.chmod(0o700)
    assert (
        a.AccountForm(provider="anthropic", kind="claude_login", label="Claude").normalized()["kind"]
        == "claude_login"
    )
    original = builtins.open
    original_os = os.open
    original_io = io.open

    def guarded(file, *args, **kwargs):
        assert Path(file).name != ".credentials.json"
        return original(file, *args, **kwargs)

    def guarded_os(file, *args, **kwargs):
        assert Path(file).name != ".credentials.json"
        return original_os(file, *args, **kwargs)

    def guarded_io(file, *args, **kwargs):
        if not isinstance(file, int):
            assert Path(file).name != ".credentials.json"
        return original_io(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", guarded)
    monkeypatch.setattr(io, "open", guarded_io)
    monkeypatch.setattr(os, "open", guarded_os)
    assert credential_for(account, "claude", "claude_login", verify=True) == "claude_login"
    assert a._credential_present(tmp_path, {"id": identity, "kind": "claude_login"})
    with borrow_login(
        tmp_path, identity, "a" * 16, kind="claude_login", stop=lambda: False, wait_s=0, alive=lambda _: False
    ) as loan:
        assert loan.login_dir == account / "login"
        loan.finished()
        assert not loan.marker.exists()
    path.chmod(0o000)
    with pytest.raises(LoginRejected):
        credential_for(account, "claude", "claude_login")
    path.chmod(0o600)
    (account / "token").touch()
    with pytest.raises(LoginRejected):
        credential_for(account, "claude", "claude_login")


@pytest.mark.parametrize("name", [".oauth_refresh.lock", ".oauth_refresh.lock.owner"])
@pytest.mark.parametrize("shape", ["file", "directory", "symlink"])
def test_stale_locks_only_after_extinction(tmp_path, name, shape):
    identity = uuid4().hex
    account = tmp_path / "runtime/accounts" / identity
    credentials(account / "login")
    lock = account / "login" / name
    outside = tmp_path / "outside"
    outside.write_text("keep")
    if shape == "directory":
        lock.mkdir()
        (lock / "child").touch()
    elif shape == "symlink":
        lock.symlink_to(outside)
    else:
        lock.touch()
    (account / "login.run").write_text("b" * 16)
    with pytest.raises(LoginRejected, match="login_busy"):
        with borrow_login(
            tmp_path,
            identity,
            "a" * 16,
            alive=lambda _: True,
            kind="claude_login",
            stop=lambda: False,
            wait_s=0,
        ):
            pytest.fail("busy loan accepted")
    assert lock.exists()
    with borrow_login(
        tmp_path, identity, "a" * 16, alive=lambda _: False, kind="claude_login", stop=lambda: False, wait_s=0
    ):
        assert not lock.exists()
        assert not lock.is_symlink()
    assert outside.read_text() == "keep"


@pytest.mark.parametrize(
    "point", ["intent", "backup", "temporary", "fsync", "rename", "directory", "confirmed"]
)
@pytest.mark.parametrize("existing", [False, True])
def test_directory_journal_crash(engine, db, tmp_path, point, existing):
    identity = uuid4().hex
    first = credentials(tmp_path / "first")
    old_inode = first.stat().st_ino
    if existing:
        a.store_signin(
            engine, tmp_path, identity, first.parent, provider="anthropic", label="Claude", identity_key=None
        )
    second = credentials(tmp_path / "second")
    new_inode = second.stat().st_ino

    def crash(at):
        if at == point:
            raise RuntimeError("interrupted")

    with pytest.raises(RuntimeError, match="interrupted"):
        a.store_signin(
            engine,
            tmp_path,
            identity,
            second.parent,
            provider="anthropic",
            label="Claude",
            identity_key=None,
            checkpoint=crash,
        )
    a.reconcile_signins(engine, tmp_path)
    a.reconcile_signins(engine, tmp_path)
    path = tmp_path / "runtime/accounts" / identity / "login/.credentials.json"
    if point == "confirmed":
        assert path.stat().st_ino == new_inode
    elif existing:
        assert path.stat().st_ino == old_inode
    else:
        assert not path.exists()
    with engine.connect() as conn:
        row = (
            conn.execute(select(t.runtime_account).where(t.runtime_account.c.id == identity))
            .mappings()
            .one_or_none()
        )
    assert (row is not None) == (existing or point == "confirmed")
    if row:
        assert row["kind"] == "claude_login"
        assert row["identity_key"] is None
        assert row["needs_signin_at"] is None


def test_terminal_claude_environment_status_and_signin_again(engine, db, tmp_path, monkeypatch):
    calls = []
    refused = False

    def run(argv, **kwargs):
        import subprocess

        env = kwargs["env"]
        login_dir = Path(env["CLAUDE_SECURESTORAGE_CONFIG_DIR"])
        assert login_dir.lstat().st_mode & 0o777 == 0o700
        assert set(env) == {"PATH", "HOME", "TERM", "CLAUDE_CONFIG_DIR", "CLAUDE_SECURESTORAGE_CONFIG_DIR"}
        assert not any(key in kwargs for key in ("capture_output", "stdin"))
        calls.append(argv[1:])
        if argv[1:] == ["auth", "login"]:
            assert not any(key in kwargs for key in ("stdout", "stderr"))
            credentials(Path(env["CLAUDE_SECURESTORAGE_CONFIG_DIR"]))
        else:
            assert kwargs["stdout"] == subprocess.DEVNULL
            assert kwargs["stderr"] == subprocess.DEVNULL
            if refused:
                raise subprocess.CalledProcessError(1, argv)

    identity = login_account(engine, tmp_path, Path("/fake/claude"), "Claude", cli="claude", run=run)
    assert calls == [["auth", "login"], ["auth", "status"]]
    path = tmp_path / "runtime/accounts" / identity / "login/.credentials.json"
    inode = path.stat().st_ino
    refused = True
    with pytest.raises(OwnerError):
        login_account(
            engine, tmp_path, Path("/fake/claude"), "Claude", cli="claude", account_id=identity, run=run
        )
    assert path.stat().st_ino == inode
    refused = False
    assert (
        login_account(
            engine, tmp_path, Path("/fake/claude"), "Claude", cli="claude", account_id=identity, run=run
        )
        == identity
    )
    assert path.stat().st_ino != inode
    with borrow_login(
        tmp_path,
        identity,
        "a" * 16,
        kind="claude_login",
        stop=Event().is_set,
        wait_s=0,
        alive=lambda _: False,
    ):
        with pytest.raises(OwnerError):
            login_account(
                engine, tmp_path, Path("/fake/claude"), "Claude", cli="claude", account_id=identity, run=run
            )
    a.remove_account(engine, tmp_path, identity)
    assert not path.parent.exists()


@pytest.mark.parametrize(
    "output",
    [
        b"Not logged in. Please run /login",
        b'{"type":"result","is_error":true,"result":"Not logged in. Please run /login"}',
        b'{"type":"result","is_error":true,"api_error_status":401}',
        b'{"type":"result","is_error":true,"api_error_status":403}',
    ],
)
def test_lost_login_is_auth(output):
    refusal = ClaudeDriver().refusal(output)
    assert refusal is not None and refusal.kind == "auth"


def test_controller_mount_and_environment(tmp_path):
    from aegisflow.runtime.control_image import ControlSpec
    from aegisflow.runtime.controller import CliSession
    from aegisflow.runtime.profiles import BinaryIdentity

    spec = ControlSpec(
        install_id="test",
        attempt_id="attempt",
        request_id="request",
        image="sha256:" + "a" * 64,
        network="net",
        uid=1000,
        gid=1000,
        stop_timeout=5,
        run_dir=tmp_path / "run",
        state_dir=tmp_path / "state",
        home_dir=tmp_path / "home",
        cli_path=tmp_path / "cli",
        login_dir=tmp_path / "login",
    )
    mounts = tuple(a for a in spec.argv() if a.startswith("type=bind"))
    assert f"type=bind,src={tmp_path / 'login'},dst=/login" in mounts
    assert not any("/run/secret/token" in a for a in mounts)
    assert not any("dst=/opt/cli/codex-code-mode-host" in a for a in mounts)
    (tmp_path / "codex-code-mode-host").touch()
    host = tmp_path / "codex-code-mode-host"
    assert f"type=bind,src={host},dst=/opt/cli/codex-code-mode-host,readonly" in spec.argv()
    session = CliSession(
        credential="claude_login",
        token_path=None,
        attempt_id="attempt",
        request_id="request",
        generation=1,
        policy_epoch=1,
        binary=BinaryIdentity(path="/fake/claude", version="2.1.332", sha256="a" * 64),
        tools=(),
        prompt="OK",
        model="fake",
        proxy_url="http://proxy:8080",
        network="net",
        data_dir=tmp_path,
        timeout_s=1,
    )
    driver = ClaudeDriver()
    config = driver.session_config(session)
    assert config["secret_env"] is None
    assert config["env"]["CLAUDE_SECURESTORAGE_CONFIG_DIR"] == "/login"
    assert not any(n.startswith("ANTHROPIC_") or n == "CLAUDE_CODE_OAUTH_TOKEN" for n in config["env"])
    assert driver.hosts("claude_login") == ("api.anthropic.com", "platform.claude.com")
    assert driver.hosts("api_key") == ("api.anthropic.com",)
    for kind, secret in [("api_key", "ANTHROPIC_API_KEY")]:
        old = driver.session_config(session.model_copy(update={"credential": kind}))
        assert old["secret_env"] == secret
        assert "CLAUDE_SECURESTORAGE_CONFIG_DIR" not in old["env"]


def test_no_secret_paste_for_claude_login(engine, db, tmp_path):
    from sqlalchemy import insert

    from aegisflow.runtime.sealed_box import WorkerBox

    WorkerBox(engine, tmp_path)
    owner = uuid4().hex
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id=owner, kind="owner", name="Owner"))
    with engine.begin() as conn:
        with pytest.raises(a.AccountError, match="form_invalid"):
            a.create_draft(
                conn,
                owner,
                a.AccountForm(provider="anthropic", kind="claude_login", label="Claude"),
                uuid4().hex,
            )


def test_restore_invalidates_and_check_credentials_never_opens_login(engine, db, tmp_path, monkeypatch):
    from aegisflow.runtime.sealed_box import WorkerBox

    identity = uuid4().hex
    path = credentials(tmp_path / "incoming")
    a.store_signin(
        engine, tmp_path, identity, path.parent, provider="anthropic", label="Claude", identity_key=None
    )
    original = os.open

    def guarded(file, *args, **kwargs):
        assert Path(file).name != ".credentials.json"
        return original(file, *args, **kwargs)

    monkeypatch.setattr(os, "open", guarded)
    a.check_credentials(engine, tmp_path)
    WorkerBox(engine, tmp_path)
    a.reset_box(engine, tmp_path)
    with engine.connect() as conn:
        assert (
            conn.scalar(select(t.runtime_account.c.needs_signin_at).where(t.runtime_account.c.id == identity))
            is None
        )
    with engine.begin() as conn:
        a.invalidate_restored_accounts(conn)
    with engine.connect() as conn:
        row = (
            conn.execute(select(t.runtime_account).where(t.runtime_account.c.id == identity)).mappings().one()
        )
        assert row["needs_signin_code"] == "restored"
    a.remove_account(engine, tmp_path, identity)
    assert not (tmp_path / "runtime/accounts" / identity / "login").exists()


def test_schema_downgrade_refuses_login_rows(engine, db, tmp_path):
    from alembic import command
    from alembic.script import ScriptDirectory
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError

    from aegisflow.db.migrate import alembic_config

    identity = uuid4().hex
    path = credentials(tmp_path / "incoming")
    a.store_signin(
        engine, tmp_path, identity, path.parent, provider="anthropic", label="Claude", identity_key=None
    )
    with engine.connect() as conn:
        head = ScriptDirectory.from_config(alembic_config(conn)).get_current_head()
    with pytest.raises(DBAPIError, match="claude_login_accounts_exist"):
        with engine.begin() as conn:
            command.downgrade(alembic_config(conn), "0021_library_scan")
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT version_num FROM alembic_version")) == head


def test_terminal_real_fake_cli(engine, db, tmp_path, capfd, monkeypatch):
    import sys

    binary = tmp_path / "fake-claude"
    binary.write_text(f"""#!{sys.executable}
import os, sys
from pathlib import Path
assert set(os.environ) <= {{'PATH', 'HOME', 'TERM', 'CLAUDE_CONFIG_DIR',
                           'CLAUDE_SECURESTORAGE_CONFIG_DIR', 'LC_CTYPE'}}
assert Path(os.environ['HOME']).stat().st_mode & 0o777 == 0o700
login = Path(os.environ['CLAUDE_SECURESTORAGE_CONFIG_DIR'])
if sys.argv[1:] == ['auth', 'login']:
    login.mkdir(mode=0o700, exist_ok=True)
    credential = login / '.credentials.json'
    credential.write_text('test-' + str(os.getpid()))
    credential.chmod(0o600)
    (login / 'discard').touch()
    print('terminal-login-visible')
elif sys.argv[1:] == ['auth', 'status']:
    print('status-output-must-be-discarded')
    sys.exit(1 if Path({str(tmp_path / "refuse")!r}).exists() else 0)
else:
    sys.exit(2)
""")
    binary.chmod(0o700)
    monkeypatch.setenv("ANTHROPIC_API_KEY", uuid4().hex)
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", uuid4().hex)
    identity = login_account(engine, tmp_path, binary, "Claude", cli="claude")
    output = capfd.readouterr()
    assert "terminal-login-visible" in output.out
    assert "status-output-must-be-discarded" not in output.out + output.err
    folder = tmp_path / "runtime/accounts" / identity / "login"
    assert tuple(p.name for p in folder.iterdir()) == (".credentials.json",)
    assert not tuple((tmp_path / "runtime").glob("signin-terminal-*"))
    (tmp_path / "refuse").touch()
    with pytest.raises(OwnerError):
        login_account(engine, tmp_path, binary, "Claude", cli="claude", account_id=identity)
    assert tuple(p.name for p in folder.iterdir()) == (".credentials.json",)


@pytest.mark.parametrize("code", ["ok", "key", "quota"])
def test_account_check_uses_directory_loan_and_auth_needs_signin(engine, db, tmp_path, monkeypatch, code):
    from types import SimpleNamespace

    from sqlalchemy import insert, update

    from aegisflow.runtime import account_check
    from aegisflow.runtime.sealed_box import WorkerBox

    box = WorkerBox(engine, tmp_path)
    owner = uuid4().hex
    identity = uuid4().hex
    incoming = credentials(tmp_path / "incoming")
    a.store_signin(
        engine, tmp_path, identity, incoming.parent, provider="anthropic", label="Claude", identity_key=None
    )
    form = a.AccountForm(provider="anthropic", kind="claude_login", label="Claude", models=("small", "small"))
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id=owner, kind="owner", name="Owner"))
        item = a.create_draft(conn, owner, form, None, account_id=identity, purpose="models")
        conn.execute(
            update(t.runtime_account_draft)
            .where(t.runtime_account_draft.c.id == item["id"])
            .values(result={"lines": ["allow"], "models": [{"model": "small", "status": "not_checked"}]})
        )
    calls = []

    def ask(*args, **kwargs):
        assert kwargs["secret"] is None
        assert kwargs["loan"].login_dir == tmp_path / "runtime/accounts" / identity / "login"
        calls.append(kwargs["credential"])
        return SimpleNamespace(code=code)

    monkeypatch.setattr(account_check, "ask_model", ask)
    monkeypatch.setattr(a, "read_credential", lambda *_: pytest.fail("must not read credential"))
    assert account_check.run_check(
        engine,
        box,
        item["id"],
        "worker",
        docker=object(),
        binaries={"claude": lambda: object()},
        stop=Event(),
    )
    assert calls == ["claude_login"]
    with engine.connect() as conn:
        row = (
            conn.execute(select(t.runtime_account).where(t.runtime_account.c.id == identity)).mappings().one()
        )
        assert (row["needs_signin_at"] is not None) == (code == "key")


def test_terminal_queues_existing_models_check(engine, db, tmp_path):
    from sqlalchemy import insert

    owner = uuid4().hex
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id=owner, kind="owner", name="Owner"))

    def run(argv, **kwargs):
        if argv[-1] == "login":
            credentials(Path(kwargs["env"]["CLAUDE_SECURESTORAGE_CONFIG_DIR"]))

    identity = login_account(engine, tmp_path, Path("/fake/claude"), "Claude", cli="claude", run=run)
    with engine.connect() as conn:
        row = (
            conn.execute(
                select(t.runtime_account_draft).where(t.runtime_account_draft.c.account_id == identity)
            )
            .mappings()
            .one()
        )
        assert row["purpose"] == "models"
        assert row["state"] == "pending"
        assert row["credential_ciphertext"] is None


def test_backup_excludes_login_directory(engine, db, tmp_path, settings, monkeypatch):
    from aegisflow.admin import backup

    identity = uuid4().hex
    incoming = credentials(tmp_path / "incoming")
    a.store_signin(
        engine,
        settings.data_dir,
        identity,
        incoming.parent,
        provider="anthropic",
        label="Claude",
        identity_key=None,
    )
    monkeypatch.setattr(
        backup, "_run_dump", lambda _url, _snapshot, destination: destination.write_bytes(b"dump")
    )
    original = os.open

    def guarded(file, *args, **kwargs):
        assert Path(file).name != ".credentials.json"
        return original(file, *args, **kwargs)

    monkeypatch.setattr(os, "open", guarded)
    bundle = backup.create_backup(settings, tmp_path / "backups")
    assert not any(p.name in ("login", ".credentials.json") for p in bundle.rglob("*"))


def test_real_cli_renews_in_account_directory(docker, tmp_path, monkeypatch, record_property):
    import shutil
    import subprocess

    from aegisflow.runtime.control_image import ensure_control_image

    source = shutil.which("claude")
    if source is None:
        pytest.skip("Không có Claude CLI")
    monkeypatch.syspath_prepend(str(Path(__file__).parent))
    from tests.runtime.claude_login_probe import Experiment

    binary = tmp_path / "cli"
    shutil.copyfile(Path(source).resolve(), binary)
    binary.chmod(0o700)
    version = subprocess.run(
        [str(binary), "--version"],
        env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", "CLAUDE_CONFIG_DIR": str(tmp_path / "version")},
        capture_output=True,
        check=True,
        timeout=10,
    )
    record_property("cli_version", version.stdout.decode().strip())
    experiment = Experiment(tmp_path, binary, ensure_control_image(docker))
    experiment.install = docker.install_id
    experiment.network = "login-" + docker.install_id
    identity = uuid4().hex
    directory = tmp_path / "runtime/accounts" / identity / "login"
    directory.mkdir(parents=True, mode=0o700)
    try:
        experiment.start()
        experiment.reset()
        experiment.credentials(directory)
        old_inode = (directory / ".credentials.json").stat().st_ino
        for _ in range(2):
            with borrow_login(
                tmp_path,
                identity,
                "a" * 16,
                kind="claude_login",
                stop=lambda: False,
                wait_s=0,
                alive=lambda _: False,
            ) as loan:
                runs = experiment.group(loan.login_dir, secure=True)
                assert experiment.finish(runs) == [0]
                loan.finished()
        assert not (directory.parent / "login.runs" / ("a" * 16)).exists()
        assert (directory / ".credentials.json").stat().st_ino != old_inode
        assert sum(event["kind"] == "refresh_enter" for event in experiment.events()) == 1
        assert not (directory.parent / "login.run").exists()
        (directory / ".credentials.json").unlink()
        runs = experiment.group(directory, secure=True, argv=("auth", "status"))
        assert experiment.finish(runs) == [1]
        runs = experiment.group(directory, secure=True)
        assert experiment.finish(runs) == [1]
        output = (runs[0][1] / "output").read_bytes() + (runs[0][1] / "error").read_bytes()
        refusal = ClaudeDriver().refusal(output)
        assert refusal is not None and refusal.kind == "auth"
    finally:
        experiment.close()


@pytest.mark.parametrize(
    "cli,credential,token,loan_kind",
    [
        ("claude", "claude_login", True, "claude_login"),
        ("claude", "claude_login", False, None),
        ("codex", "claude_login", False, "claude_login"),
        ("claude", "claude_login", False, "chatgpt"),
        ("claude", "claude_login", True, "claude_login"),
        ("claude", "api_key", True, "claude_login"),
    ],
)
def test_controller_refuses_wrong_combinations(tmp_path, cli, credential, token, loan_kind):
    from unittest.mock import Mock

    from aegisflow.runtime.broker import Broker
    from aegisflow.runtime.controller import CliSession, run_cli
    from aegisflow.runtime.docker import Docker
    from aegisflow.runtime.login import LoginLoan
    from aegisflow.runtime.profiles import BinaryIdentity, ProfileRejected

    session = CliSession(
        cli=cli,
        credential=credential,
        token_path=tmp_path / "token" if token else None,
        attempt_id="attempt",
        request_id="request",
        generation=1,
        policy_epoch=1,
        binary=BinaryIdentity(path="/fake/cli", version="2.1.332", sha256="a" * 64),
        tools=(),
        prompt="OK",
        model="fake",
        proxy_url="http://proxy:8080",
        network="net",
        data_dir=tmp_path,
        timeout_s=1,
    )
    loan = LoginLoan(tmp_path, "a" * 16, loan_kind, -1, exclusive=False) if loan_kind else None
    with pytest.raises(ProfileRejected, match="credential_invalid"):
        run_cli(
            Mock(spec=Docker), session, Mock(spec=Broker), stop=Event(), on_started=lambda *_: None, loan=loan
        )


def test_metadata_rejects_symlinks_and_empty_login(tmp_path):
    from aegisflow.runtime.login import claude_login_present

    path = credentials(tmp_path / "login")
    assert claude_login_present(path.parent)
    target = tmp_path / "outside"
    path.rename(target)
    path.symlink_to(target)
    assert not claude_login_present(path.parent)
    path.unlink()
    path.touch(mode=0o600)
    assert not claude_login_present(path.parent)
    path.parent.chmod(0o755)
    assert not claude_login_present(path.parent)


def test_downgrade_restores_previous_kind_constraint(engine, db):
    from alembic import command
    from sqlalchemy import insert
    from sqlalchemy.exc import IntegrityError

    from aegisflow.db.migrate import alembic_config, migrate

    with engine.begin() as conn:
        command.downgrade(alembic_config(conn), "0021_library_scan")
        with pytest.raises(IntegrityError):
            with conn.begin_nested():
                conn.execute(
                    insert(t.runtime_account).values(
                        id=uuid4().hex,
                        provider="anthropic",
                        kind="claude_login",
                        label="Claude",
                        status="active",
                    )
                )
        migrate(conn)


def test_signin_does_not_switch_existing_account_kind(engine, db, tmp_path):
    from sqlalchemy import insert

    identity = uuid4().hex
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_account).values(
                id=identity, provider="anthropic", kind="api_key", label="API", status="active"
            )
        )
    incoming = credentials(tmp_path / "incoming")
    with pytest.raises(a.AccountError, match="credential_changed"):
        a.store_signin(
            engine,
            tmp_path,
            identity,
            incoming.parent,
            provider="anthropic",
            label="Claude",
            identity_key=None,
        )


def test_admin_command_routes_claude_and_named_account(engine, db, tmp_path, monkeypatch, capsys):
    from aegisflow.admin import cli
    from aegisflow.settings import Settings

    calls = []
    settings = Settings(database_url=str(engine.url), data_dir=tmp_path, claude_path=Path("/fake/claude"))
    monkeypatch.setattr(cli.Settings, "from_env", lambda _: settings)
    monkeypatch.setattr(
        cli, "login_account", lambda *args, **kwargs: calls.append((args, kwargs)) or "created"
    )
    assert cli.main(["account-login", "--cli", "claude", "--account", "a" * 32, "--label", "Claude"]) == 0
    assert calls[0][0][2] == Path("/fake/claude")
    assert calls[0][1] == {"cli": "claude", "account_id": "a" * 32}
    assert capsys.readouterr().out.strip() == "created"


def test_revoked_sweep_waits_for_loan(engine, db, tmp_path):
    from sqlalchemy import func, update

    identity = uuid4().hex
    incoming = credentials(tmp_path / "incoming")
    a.store_signin(
        engine, tmp_path, identity, incoming.parent, provider="anthropic", label="Claude", identity_key=None
    )
    directory = tmp_path / "runtime/accounts" / identity / "login"
    with borrow_login(
        tmp_path, identity, "a" * 16, kind="claude_login", stop=lambda: False, wait_s=0, alive=lambda _: False
    ):
        with engine.begin() as conn:
            conn.execute(
                update(t.runtime_account)
                .where(t.runtime_account.c.id == identity)
                .values(status="revoked", revoked_at=func.clock_timestamp())
            )
        assert a.sweep_revoked(engine, tmp_path) == 0
        assert directory.exists()
    assert a.sweep_revoked(engine, tmp_path) == 1
    assert not directory.exists()


def test_orphan_check_container_blocks_login_recovery(engine, db, tmp_path):
    import hashlib
    from types import SimpleNamespace
    from unittest.mock import Mock

    from aegisflow.runtime.docker import Docker, DockerError
    from aegisflow.runtime.login import run_alive

    check_id = "check" + uuid4().hex
    short = hashlib.sha256(check_id.encode()).hexdigest()[:16]
    observed = []

    def listing(*args, **kwargs):
        observed.append(args)
        assert "label=aegisflow.install=test" in args
        return SimpleNamespace(stdout=(check_id + "\n").encode())

    docker = Mock(spec=Docker, install_id="test", run=listing)
    assert run_alive(engine, docker, short)
    assert observed
    docker.run = lambda *a, **kw: SimpleNamespace(stdout=b"")
    assert not run_alive(engine, docker, short)

    def uncertain(*args, **kwargs):
        raise DockerError("docker_failed")

    docker.run = uncertain
    assert run_alive(engine, docker, short)


@pytest.mark.parametrize("alive", [True, False])
def test_signin_again_reconciles_marker_before_replacing(engine, db, tmp_path, alive):
    identity = uuid4().hex
    incoming = credentials(tmp_path / "incoming")
    a.store_signin(
        engine, tmp_path, identity, incoming.parent, provider="anthropic", label="Claude", identity_key=None
    )
    account = tmp_path / "runtime/accounts" / identity
    old_inode = (account / "login/.credentials.json").stat().st_ino
    (account / "login.run").write_text("b" * 16)
    new = credentials(tmp_path / "new")
    calls = []

    def check(previous):
        calls.append(previous)
        return alive

    def store():
        return a.store_signin(
            engine,
            tmp_path,
            identity,
            new.parent,
            provider="anthropic",
            label="Claude",
            identity_key=None,
            alive=check,
        )

    if alive:
        with pytest.raises(a.AccountError, match="account_busy"):
            store()
        assert (account / "login/.credentials.json").stat().st_ino == old_inode
        assert (account / "login.run").exists()
    else:
        assert store() == identity
        assert (account / "login/.credentials.json").stat().st_ino != old_inode
        assert not (account / "login.run").exists()
    assert calls == ["b" * 16]


@pytest.mark.parametrize("recover_first", [False, True])
def test_revoke_after_signin_crash_removes_journal_credentials(engine, db, tmp_path, recover_first):
    from sqlalchemy import func, update

    identity = uuid4().hex
    incoming = credentials(tmp_path / "incoming")
    a.store_signin(
        engine, tmp_path, identity, incoming.parent, provider="anthropic", label="Claude", identity_key=None
    )
    new = credentials(tmp_path / "new")

    def crash(point):
        if point == "rename":
            raise RuntimeError("interrupted")

    with pytest.raises(RuntimeError):
        a.store_signin(
            engine,
            tmp_path,
            identity,
            new.parent,
            provider="anthropic",
            label="Claude",
            identity_key=None,
            checkpoint=crash,
        )
    with engine.begin() as conn:
        conn.execute(
            update(t.runtime_account)
            .where(t.runtime_account.c.id == identity)
            .values(status="revoked", revoked_at=func.clock_timestamp())
        )
    if recover_first:
        a.reconcile_signins(engine, tmp_path)
        assert not (tmp_path / "runtime/accounts" / identity / "login").exists()
    else:
        a.sweep_revoked(engine, tmp_path)
        assert not tuple((tmp_path / "runtime/accounts" / identity).rglob(".credentials.json"))
    a.reconcile_signins(engine, tmp_path)
    a.sweep_revoked(engine, tmp_path)
    assert not tuple((tmp_path / "runtime/accounts" / identity).rglob(".credentials.json"))


def test_successful_text_is_not_auth_refusal():
    output = b'{"type":"result","is_error":false,"result":"Not logged in is an example message"}'
    assert ClaudeDriver().refusal(output) is None


@pytest.mark.parametrize("account_id", (None, "existing"))
def test_api_contract_rejects_subscription_token(account_id):
    from pydantic import ValidationError

    from aegisflow.api.accounts import AccountDraftBody

    with pytest.raises(ValidationError):
        AccountDraftBody.model_validate(
            dict(provider="anthropic", kind="setup_token", label="Old", accountId=account_id)
        )


def test_claude_device_refused_before_spawn(tmp_path):
    from aegisflow.runtime.signin_pty import SigninPTY, SigninRejected

    with pytest.raises(SigninRejected, match="method_invalid"):
        SigninPTY(tmp_path / "absent", "claude", tmp_path / "login", method="device")


def test_no_legacy_command_or_oauth_environment():
    root = Path(__file__).resolve().parents[2] / "aegisflow"
    violations = []
    for path in root.rglob("*"):
        if path.suffix not in (".py", ".sh", ".sql") or "migrations" in path.parts:
            continue
        for line in path.read_text().splitlines():
            if "setup-token" in line or "CLAUDE_CODE_OAUTH_TOKEN" in line:
                violations.append(path.relative_to(root).as_posix())
    assert violations == []


def test_page_has_no_token_choice():
    root = Path(__file__).resolve().parents[3]
    for name in ("account-add.tsx", "account-form.tsx", "choice-messages.ts"):
        content = (root / "web/src/features/runtime" / name).read_text()
        assert "setup_token" not in content
        assert "Paste an existing Claude token" not in content


def test_fake_claude_has_no_subscription_token_branch():
    from aegisflow.testing.signin import _CLAUDE

    assert "Long-lived authentication token created" not in _CLAUDE


def test_old_draft_response_remains_readable():
    from aegisflow.api.accounts import FormView

    assert (
        FormView.model_validate({"provider": "anthropic", "kind": "setup_token", "label": "Old"}).kind
        == "setup_token"
    )
