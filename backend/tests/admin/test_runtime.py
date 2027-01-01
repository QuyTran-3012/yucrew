import getpass
import hashlib
import json
from datetime import UTC, datetime

import pytest
from sqlalchemy import select, update

import aegisflow.admin.runtime as runtime
from aegisflow.admin import cli
from aegisflow.admin.owner import OwnerError
from aegisflow.admin.runtime import add_account, certify, revoke_account, validate_report
from aegisflow.contracts.base import canonical_json
from aegisflow.db.tables import audit_log, runtime_account, runtime_profile
from aegisflow.runtime.conformance import CASE_IDS, CODEX_CASES
from tests.api.conftest import *  # noqa: F403


def report(status="pass"):
    value = {
        "status": "certified",
        "profile": {
            "id": "p",
            "cli": "claude",
            "version": "2.1.332",
            "os": "linux",
            "backend": "fake",
            "binary_sha256": "a" * 64,
        },
        "cases": [{"id": case, "status": status} for case in CASE_IDS],
    }
    value["digest"] = hashlib.sha256(canonical_json(value)).hexdigest()
    return value


def codex_report():
    value = report()
    value["profile"].update(id="codex-linux", cli="codex")
    value["profile"]["version"] = "0.171.0"
    value["cases"] = [{"id": case, "status": "pass"} for case in CODEX_CASES]
    value["exceptions"] = ["codex-mcp-resources"]
    value.pop("digest")
    value["digest"] = hashlib.sha256(canonical_json(value)).hexdigest()
    return value


@pytest.mark.parametrize("status", ["fail", "blocked", "skipped"])
def test_enable_rejects_nonpassing_cases(status):
    with pytest.raises(OwnerError):
        validate_report(report(status))


def test_certification_rejects_tampered_digest():
    value = report()
    value["status"] = "blocked"
    with pytest.raises(OwnerError):
        validate_report(value)


@pytest.mark.parametrize(
    "exceptions", [None, [], ["codex-mcp-resources", "codex-mcp-resources"], ["unknown"]]
)
def test_report_exceptions_must_match_profile(exceptions):
    value = codex_report()
    if exceptions is None:
        value.pop("exceptions")
    else:
        value["exceptions"] = exceptions
    value.pop("digest", None)
    value["digest"] = hashlib.sha256(canonical_json(value)).hexdigest()
    with pytest.raises(OwnerError, match="report exceptions not valid"):
        validate_report(value)


@pytest.mark.parametrize("exceptions", [[], ["codex-mcp-resources"]])
def test_claude_report_rejects_exception_key(exceptions):
    value = report()
    value["profile"]["id"] = "claude-linux"
    value["exceptions"] = exceptions
    value.pop("digest", None)
    value["digest"] = hashlib.sha256(canonical_json(value)).hexdigest()
    with pytest.raises(OwnerError, match="report exceptions not valid"):
        validate_report(value)


def test_account_file_is_private_and_removed_on_revoke(engine, db, tmp_path):
    token = "fake-" + "credential-" + "value"
    account = add_account(engine, tmp_path, "anthropic", "test label", lambda: token)
    path = tmp_path / "runtime" / "accounts" / account / "token"
    assert path.read_text() == token
    assert path.stat().st_mode & 0o777 == 0o600
    assert db.scalar(select(runtime_account.c.kind)) == "api_key"
    assert token not in str(db.execute(select(runtime_account)).all())
    assert token not in str(db.execute(select(audit_log)).all())
    revoke_account(engine, tmp_path, account)
    assert not path.exists()
    assert db.execute(select(runtime_account.c.status, runtime_account.c.epoch)).one() == ("revoked", 2)


def test_openai_account_key_is_only_stored_in_private_file(engine, db, tmp_path):
    key = "fake-" + "openai-key-material"
    account = add_account(engine, tmp_path, "openai", "test label", lambda: key)
    path = tmp_path / "runtime" / "accounts" / account / "token"
    assert path.read_text() == key
    assert db.scalar(select(runtime_account.c.kind)) == "api_key"
    assert key not in str(db.execute(select(runtime_account)).all())
    assert key not in str(db.execute(select(audit_log)).all())


def test_cli_rejects_missing_terms_before_enabling(monkeypatch, capsys):
    monkeypatch.setattr(
        cli.Settings, "from_env", lambda _: pytest.fail("must reject before opening database")
    )
    assert cli.main(["runtime-enable", "--profile", "p"]) != 0
    assert "terms" in capsys.readouterr().err


def test_hidden_input_rejects_mismatch_and_unavailable_terminal(monkeypatch):
    answers = iter(("first", "second"))
    monkeypatch.setattr(getpass, "getpass", lambda _: next(answers))
    with pytest.raises(OwnerError, match="passwords do not match"):
        cli._ask_password()

    monkeypatch.setattr(getpass, "getpass", lambda _: (_ for _ in ()).throw(getpass.GetPassWarning()))
    with pytest.raises(OwnerError):
        cli._ask_password()


def test_api_key_prompts_and_rejects_whitespace(monkeypatch):
    prompts = []
    answers = iter(("token-value", "token-value"))
    monkeypatch.setattr(getpass, "getpass", lambda prompt: prompts.append(prompt) or next(answers))
    assert (
        cli._ask_password("Anthropic API key: ", "Repeat key: ", "the entries do not match") == "token-value"
    )
    assert prompts == ["Anthropic API key: ", "Repeat key: "]


def test_certify_rejects_unknown_profile_and_records_id(engine, db, tmp_path):
    value = report()
    value["profile"]["id"] = "unknown"
    value["digest"] = hashlib.sha256(
        canonical_json({k: v for k, v in value.items() if k != "digest"})
    ).hexdigest()
    path = tmp_path / "report.json"
    path.write_text(json.dumps(value))
    with pytest.raises(OwnerError):
        certify(engine, path)

    value["profile"]["id"] = "claude-linux"
    value["digest"] = hashlib.sha256(
        canonical_json({k: v for k, v in value.items() if k != "digest"})
    ).hexdigest()
    path.write_text(json.dumps(value))
    certify(engine, path)
    audit = db.execute(select(audit_log).where(audit_log.c.action == "runtime.certify")).one()
    assert audit.detail == {"profile": "claude-linux"}


@pytest.mark.parametrize("cli,version", [("claude", "99.0.0"), ("codex", "99.0.0")])
def test_certify_rejects_unsupported_cli_version_without_writes(engine, db, tmp_path, cli, version):
    value = codex_report() if cli == "codex" else report()
    profile_id = "codex-linux" if cli == "codex" else "claude-linux"
    value["profile"].update(id=profile_id, cli=cli, version=version)
    value["digest"] = hashlib.sha256(
        canonical_json({k: v for k, v in value.items() if k != "digest"})
    ).hexdigest()
    path = tmp_path / "unsupported.json"
    path.write_text(json.dumps(value))
    with pytest.raises(OwnerError, match="cli_version_unknown"):
        certify(engine, path)
    assert db.execute(select(runtime_profile).where(runtime_profile.c.id == profile_id)).one_or_none() is None
    assert db.execute(select(audit_log).where(audit_log.c.action == "runtime.certify")).all() == []


@pytest.mark.parametrize("cli", ["claude", "codex"])
def test_unknown_certified_version_cannot_enable_but_can_disable(engine, db, tmp_path, cli):
    value = codex_report() if cli == "codex" else report()
    profile_id = "codex-linux" if cli == "codex" else "claude-linux"
    value["profile"].update(id=profile_id, cli=cli)
    value["digest"] = hashlib.sha256(
        canonical_json({k: v for k, v in value.items() if k != "digest"})
    ).hexdigest()
    path = tmp_path / "supported.json"
    path.write_text(json.dumps(value))
    certify(engine, path)
    db.execute(update(runtime_profile).where(runtime_profile.c.id == profile_id).values(cli_version="99.0.0"))
    db.commit()
    before = db.execute(
        select(runtime_profile.c.revision).where(runtime_profile.c.id == profile_id)
    ).scalar_one()
    message = "cli_version_unknown"
    with pytest.raises(OwnerError, match=message):
        runtime.set_enabled(
            engine,
            profile_id,
            enabled=True,
            accept_terms=True,
            accept_exceptions=("codex-mcp-resources",) if cli == "codex" else (),
        )
    assert (
        db.execute(select(runtime_profile.c.revision).where(runtime_profile.c.id == profile_id)).scalar_one()
        == before
    )
    runtime.set_enabled(engine, profile_id, enabled=False)
    assert (
        db.execute(select(runtime_profile.c.status).where(runtime_profile.c.id == profile_id)).scalar_one()
        == "disabled"
    )


def test_codex_certify_enable_requires_exception_acceptance_and_recertify_resets(
    monkeypatch, engine, db, database_url, tmp_path
):
    monkeypatch.setenv("YUCREW_DATABASE_URL", database_url)
    monkeypatch.setenv("YUCREW_DATA_DIR", str(tmp_path))
    value = codex_report()
    path = tmp_path / "codex-report.json"
    path.write_text(json.dumps(value))
    certify(engine, path)
    with pytest.raises(OwnerError, match="exceptions must be accepted: codex-mcp-resources"):
        runtime.set_enabled(engine, "codex-linux", enabled=True, accept_terms=True)
    assert (
        db.execute(select(runtime_profile.c.status).where(runtime_profile.c.id == "codex-linux")).scalar_one()
        == "certified"
    )
    assert (
        cli.main(
            [
                "runtime-enable",
                "--profile",
                "codex-linux",
                "--accept-terms",
                "--accept-exception",
                "codex-mcp-resources",
            ]
        )
        == 0
    )
    audit = db.execute(select(audit_log).where(audit_log.c.action == "runtime.enable")).one()
    assert audit.detail == {"profile": "codex-linux", "exceptions": ["codex-mcp-resources"]}
    certify(engine, path)
    assert (
        db.execute(select(runtime_profile.c.status).where(runtime_profile.c.id == "codex-linux")).scalar_one()
        == "certified"
    )


def test_ops_certification_report_is_saved_through_runtime_admin(engine, db):
    from aegisflow.contracts.base import canonical_json
    from aegisflow.ops.loop import Loop

    value = report()
    value["profile"]["id"] = "claude-linux"
    value.pop("digest")
    value["digest"] = hashlib.sha256(canonical_json(value)).hexdigest()

    class FakeBox:
        def certify(self, cli, progress):
            assert cli == "claude"
            progress(12, 12)
            return {"exitCode": 0, "report": value}

    loop = Loop(engine, FakeBox(), lambda: datetime.now(UTC))
    code, output = loop._execute({"id": "box-cert", "action": "certify", "input": {"cli": "claude"}})
    assert code is None
    assert output["report"] == value
    stored = (
        db.execute(select(runtime_profile).where(runtime_profile.c.id == "claude-linux")).mappings().one()
    )
    assert stored["status"] == "certified"
    assert stored["report"] == value

    failed = dict(value)
    failed["profile"] = dict(value["profile"])
    failed["cases"] = [dict(case) for case in value["cases"]]
    failed["cases"][0]["status"] = "fail"
    failed["status"] = "failed"
    failed.pop("digest")
    failed["digest"] = hashlib.sha256(canonical_json(failed)).hexdigest()

    class FailedBox:
        def certify(self, cli, progress):
            return {"exitCode": 1, "report": failed}

    code, output = Loop(engine, FailedBox(), lambda: datetime.now(UTC))._execute(
        {"id": "box-cert-failed", "action": "certify", "input": {"cli": "claude"}}
    )
    assert code == "certification_failed"
    assert output["report"] == failed
    stored = (
        db.execute(select(runtime_profile).where(runtime_profile.c.id == "claude-linux")).mappings().one()
    )
    assert stored["status"] == "certified"
    assert stored["report"] == value


def test_account_audit_has_id_and_invalid_tokens_write_nothing(engine, db, tmp_path):
    token = "fake-" + "credential-" + "value"
    account = add_account(engine, tmp_path, "anthropic", "test label", lambda: token)
    audit = db.execute(select(audit_log).where(audit_log.c.action == "account.add")).one()
    assert audit.detail == {"account": account}
    with pytest.raises(OwnerError):
        add_account(engine, tmp_path, "anthropic", "bad", lambda: " token")
    assert len(list((tmp_path / "runtime" / "accounts").iterdir())) == 1


def test_account_add_rolls_back_file_and_directory_on_audit_failure(monkeypatch, engine, tmp_path):
    from aegisflow.runtime import accounts

    original = accounts.insert

    def fail_audit(table, *args, **kwargs):
        if table is audit_log:
            raise RuntimeError("audit failure")
        return original(table, *args, **kwargs)

    monkeypatch.setattr(accounts, "insert", fail_audit)
    with pytest.raises(RuntimeError):
        add_account(engine, tmp_path, "anthropic", "test label", lambda: "fake-token")
    assert not list((tmp_path / "runtime" / "accounts").iterdir())


def test_account_add_refuses_runtime_symlink(engine, tmp_path):
    target = tmp_path / "outside"
    target.mkdir()
    (tmp_path / "runtime").symlink_to(target, target_is_directory=True)
    with pytest.raises(OSError):
        add_account(engine, tmp_path, "anthropic", "test label", lambda: "fake-token")
    assert not list(target.iterdir())


def test_cli_account_add_keeps_token_out_of_output_and_database(
    monkeypatch, capsys, engine, db, database_url, tmp_path
):
    token = "fake-" + "cli-token-value"
    monkeypatch.setenv("YUCREW_DATABASE_URL", database_url)
    monkeypatch.setenv("YUCREW_DATA_DIR", str(tmp_path))
    prompts = []
    answers = iter((token, token))
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: prompts.append(prompt) or next(answers))

    assert cli.main(["account-add", "--provider", "anthropic", "--label", "cli"]) == 0
    captured = capsys.readouterr()
    account_id = captured.out.strip()
    assert len(account_id) == 32
    assert prompts == ["Anthropic API key: ", "Repeat key: "]
    assert token not in captured.out + captured.err + str(db.execute(select(runtime_account)).all())
    assert (tmp_path / "runtime" / "accounts" / account_id / "token").read_text() == token


def test_cli_openai_account_add_uses_hidden_key_prompt_and_keeps_key_private(
    monkeypatch, capsys, engine, db, database_url, tmp_path
):
    key = "fake-" + "openai-key-material"
    monkeypatch.setenv("YUCREW_DATABASE_URL", database_url)
    monkeypatch.setenv("YUCREW_DATA_DIR", str(tmp_path))
    prompts = []
    answers = iter((key, key))
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: prompts.append(prompt) or next(answers))
    assert cli.main(["account-add", "--provider", "openai", "--label", "cli"]) == 0
    account_id = capsys.readouterr().out.strip()
    assert prompts == ["OpenAI API key: ", "Repeat key: "]
    assert key not in str(db.execute(select(runtime_account)).all())
    assert key not in str(db.execute(select(audit_log)).all())
    assert (tmp_path / "runtime" / "accounts" / account_id / "token").read_text() == key


def test_cli_account_add_invalid_token_writes_nothing(
    monkeypatch, capsys, engine, db, database_url, tmp_path
):
    monkeypatch.setenv("YUCREW_DATABASE_URL", database_url)
    monkeypatch.setenv("YUCREW_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(cli.getpass, "getpass", lambda _: " fake-token")
    assert cli.main(["account-add", "--provider", "anthropic", "--label", "bad"]) == 2
    assert not (tmp_path / "runtime").exists()
    assert db.execute(select(runtime_account)).first() is None

    monkeypatch.setattr(cli.getpass, "getpass", lambda _: (_ for _ in ()).throw(getpass.GetPassWarning()))
    assert cli.main(["account-add", "--provider", "anthropic", "--label", "missing"]) == 2
    assert not (tmp_path / "runtime").exists()
    assert db.execute(select(runtime_account)).first() is None


def test_cli_account_revoke_twice_and_unknown_audits_id(
    monkeypatch, capsys, engine, db, database_url, tmp_path
):
    monkeypatch.setenv("YUCREW_DATABASE_URL", database_url)
    monkeypatch.setenv("YUCREW_DATA_DIR", str(tmp_path))
    account_id = add_account(engine, tmp_path, "anthropic", "revoke", lambda: "fake-token")
    assert cli.main(["account-revoke", "--account", account_id]) == 0
    assert cli.main(["account-revoke", "--account", account_id]) == 0
    assert cli.main(["account-revoke", "--account", "0" * 32]) == 2
    audits = db.execute(select(audit_log).where(audit_log.c.action == "account.revoke")).all()
    assert [row.detail for row in audits] == [{"account": account_id}, {"account": account_id}]


def test_cli_runtime_certify_enable_disable_and_recertify(
    monkeypatch, capsys, engine, db, database_url, tmp_path
):
    monkeypatch.setenv("YUCREW_DATABASE_URL", database_url)
    monkeypatch.setenv("YUCREW_DATA_DIR", str(tmp_path))
    value = report()
    value["profile"]["id"] = "claude-linux"
    value["digest"] = hashlib.sha256(
        canonical_json({key: item for key, item in value.items() if key != "digest"})
    ).hexdigest()
    path = tmp_path / "report.json"
    path.write_text(json.dumps(value))

    assert cli.main(["runtime-certify", "--report", str(path)]) == 0
    assert cli.main(["runtime-enable", "--profile", "claude-linux", "--accept-terms"]) == 0
    assert cli.main(["runtime-disable", "--profile", "claude-linux"]) == 0
    value["cases"][0]["status"] = "fail"
    value["digest"] = hashlib.sha256(
        canonical_json({key: item for key, item in value.items() if key != "digest"})
    ).hexdigest()
    path.write_text(json.dumps(value))
    assert cli.main(["runtime-certify", "--report", str(path)]) == 2
    db.execute(
        update(runtime_profile)
        .where(runtime_profile.c.id == "claude-linux")
        .values(report=value, report_digest=value["digest"])
    )
    db.commit()
    assert cli.main(["runtime-enable", "--profile", "claude-linux", "--accept-terms"]) == 2
    assert cli.main(["runtime-enable", "--profile", "unknown", "--accept-terms"]) == 2
    path.write_text(json.dumps({**value, "digest": "0" * 64}))
    assert cli.main(["runtime-certify", "--report", str(path)]) == 2
    value["cases"][0]["status"] = "pass"
    value["digest"] = hashlib.sha256(
        canonical_json({key: item for key, item in value.items() if key != "digest"})
    ).hexdigest()
    path.write_text(json.dumps(value))
    assert cli.main(["runtime-certify", "--report", str(path)]) == 0
    profile = db.execute(select(runtime_profile).where(runtime_profile.c.id == "claude-linux")).one()
    assert profile.status == "certified"


def test_login_account_stores_only_valid_login(engine, db, tmp_path, monkeypatch):
    import os
    import subprocess

    token = "made-" + "up-value"
    value = {
        "auth_mode": "chatgpt",
        "OPENAI_API_KEY": None,
        "last_refresh": "now",
        "tokens": {key: token for key in ("id_token", "access_token", "refresh_token", "account_id")},
    }
    monkeypatch.setenv("PRIVATE_MARKER", "hidden")

    def fake_run(args, *, env, check):
        assert "PRIVATE_MARKER" not in env and env["HOME"] != os.environ["HOME"]
        assert args[-2:] == ["login", "--device-auth"]
        (Path(env["CODEX_HOME"]) / "auth.json").write_text(json.dumps(value))
        return subprocess.CompletedProcess(args, 0)

    from pathlib import Path

    account = runtime.login_account(engine, tmp_path, Path("/fake/codex"), "test", run=fake_run)
    folder = tmp_path / "runtime/accounts" / account
    assert (folder / "login/auth.json").stat().st_mode & 0o777 == 0o600
    assert (folder / "login").is_dir()
    assert token not in str(db.execute(select(audit_log)).all())
    (folder / ".login-left").write_text(token)
    revoke_account(engine, tmp_path, account)
    assert [path.name for path in folder.iterdir()] == ["login.lock"]


def test_codex_browser_login_command(engine, db, tmp_path):
    from pathlib import Path

    value = {
        "auth_mode": "chatgpt",
        "OPENAI_API_KEY": None,
        "last_refresh": "now",
        "tokens": {key: "value" for key in ("id_token", "access_token", "refresh_token", "account_id")},
    }

    def fake_run(args, *, env, check):
        assert args == ["/fake/codex", "login"]
        (Path(env["CODEX_HOME"]) / "auth.json").write_text(json.dumps(value))

    runtime.login_account(engine, tmp_path, Path("/fake/codex"), "test", method="browser", run=fake_run)
    with pytest.raises(OwnerError):
        runtime.login_account(engine, tmp_path, Path("/fake/claude"), "test", cli="claude", method="browser")


def test_account_login_cli_passes_method(tmp_path, monkeypatch, capsys):
    from pathlib import Path
    from types import SimpleNamespace

    from aegisflow.settings import Settings

    settings = Settings(
        database_url="postgresql+psycopg://aegisflow@127.0.0.1:5437/aegisflow_test",
        data_dir=tmp_path,
        codex_path=Path("/fake/codex"),
    )
    monkeypatch.setattr(cli.Settings, "from_env", lambda _: settings)
    monkeypatch.setattr(cli, "find_codex_binary", lambda path: path)
    monkeypatch.setattr(cli, "make_engine", lambda _: SimpleNamespace(dispose=lambda: None))
    calls = []
    monkeypatch.setattr(cli, "login_account", lambda *args, **kwargs: calls.append(kwargs) or "created")
    for method in ("device", "browser"):
        assert cli.main(["account-login", "--cli", "codex", "--method", method, "--label", "Test"]) == 0
    assert [call["method"] for call in calls] == ["device", "browser"]
    assert capsys.readouterr().out.count("created") == 2


def test_login_command_executes_fake_codex_and_rejects_failures(engine, db, tmp_path, monkeypatch, capsys):
    token = "synthetic-" + "login-value"
    value = {
        "auth_mode": "chatgpt",
        "OPENAI_API_KEY": None,
        "last_refresh": "now",
        "tokens": {key: token for key in ("id_token", "access_token", "refresh_token", "account_id")},
    }
    binary = tmp_path / "codex"
    monkeypatch.setenv("PRIVATE_MARKER", "should-not-pass")
    script = '#!/bin/sh\n[ -z "$PRIVATE_MARKER" ] || exit 9\n[ "$HOME" = "$CODEX_HOME" ] || exit 8\n'
    binary.write_text(script + "printf '%s' '" + json.dumps(value) + '\' > "$CODEX_HOME/auth.json"\n')
    binary.chmod(0o700)
    account = runtime.login_account(engine, tmp_path, binary, "test")
    assert (tmp_path / "runtime/accounts" / account / "login/auth.json").exists()
    for command in ("exit 1\n", 'printf garbage > "$CODEX_HOME/auth.json"\n'):
        binary.write_text(script + command)
        with pytest.raises(OwnerError, match="login failed") as exc:
            runtime.login_account(engine, tmp_path, binary, "test")
        assert token not in str(exc.value)
    assert len(list((tmp_path / "runtime/accounts").iterdir())) == 1
    assert token not in str(db.execute(select(audit_log)).all())
    output = capsys.readouterr()
    assert token not in output.out and token not in output.err


def test_revoke_refuses_held_login_lock(engine, db, tmp_path):
    from aegisflow.runtime.login import borrow_login

    account = add_account(engine, tmp_path, "openai", "test", lambda: "fake-" + "key")
    folder = tmp_path / "runtime/accounts" / account
    value = {
        "auth_mode": "chatgpt",
        "OPENAI_API_KEY": None,
        "last_refresh": "now",
        "tokens": {
            key: "fake-" + "value" for key in ("id_token", "access_token", "refresh_token", "account_id")
        },
    }
    (folder / "auth.json").write_text(json.dumps(value))
    with borrow_login(tmp_path, account, "b" * 16, stop=lambda: False, wait_s=1, alive=lambda _: False):
        with pytest.raises(OwnerError, match="account busy"):
            revoke_account(engine, tmp_path, account)
    revoke_account(engine, tmp_path, account)
    assert not (folder / "auth.json").exists()


def test_terminal_login_has_identity_and_reuses_shared_store(engine, db, tmp_path):
    from pathlib import Path

    from tests.runtime.test_account_signin import login

    raw = login()

    def fake_run(args, *, env, check):
        (Path(env["CODEX_HOME"]) / "auth.json").write_bytes(raw)

    first = runtime.login_account(engine, tmp_path, Path("/fake/codex"), "First", run=fake_run)
    second = runtime.login_account(engine, tmp_path, Path("/fake/codex"), "Second", run=fake_run)
    assert first == second
    row = db.execute(select(runtime_account)).mappings().one()
    assert row["identity_key"] is not None and row["enabled"]
    assert row["epoch"] == 2 and row["credential_version"] == "2"
    assert not list((tmp_path / "runtime/signin-store").iterdir())


def test_cli_account_reset_box_clears_open_session_and_draft(monkeypatch, engine, db, database_url, tmp_path):
    from uuid import uuid4

    from sqlalchemy import insert

    from aegisflow.db import tables as t
    from aegisflow.runtime import account_signin, accounts
    from aegisflow.runtime.sealed_box import BoxError, WorkerBox

    owner = uuid4().hex
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id=owner, kind="owner", name="Owner"))
    box = WorkerBox(engine, tmp_path)
    with engine.begin() as conn:
        draft = accounts.create_draft(
            conn,
            owner,
            accounts.AccountForm(provider="anthropic", kind="api_key", label="Draft"),
            "fake-" + uuid4().hex,
        )
        session = account_signin.create_session(conn, owner, "claude", "Login")
    folder = tmp_path / "runtime/signin" / session["id"]
    folder.mkdir(parents=True)
    (folder / "partial").write_bytes(b"made-" + uuid4().hex.encode())
    (tmp_path / "runtime/box.key").unlink()
    with pytest.raises(BoxError):
        WorkerBox(engine, tmp_path)
    monkeypatch.setenv("YUCREW_DATABASE_URL", database_url)
    monkeypatch.setenv("YUCREW_DATA_DIR", str(tmp_path))
    assert cli.main(["account-reset-box"]) == 0
    assert not folder.exists()
    row = db.execute(select(t.runtime_signin_session)).mappings().one()
    assert row["state"] == "failed" and row["result_code"] == "box_reset"
    assert row["pasted_code_ciphertext"] is None and row["encryption_key_id"] is None
    row = (
        db.execute(select(t.runtime_account_draft).where(t.runtime_account_draft.c.id == draft["id"]))
        .mappings()
        .one()
    )
    assert row["state"] == "failed" and row["result_code"] == "box_reset"
    assert row["credential_ciphertext"] is None
    assert WorkerBox(engine, tmp_path).public_key != box.public_key


def test_admin_add_refuses_subscription_kind_before_prompt(monkeypatch):
    monkeypatch.setattr(getpass, "getpass", lambda *_: pytest.fail("unexpected prompt"))
    with pytest.raises(SystemExit) as error:
        cli.main(["account-add", "--provider", "anthropic", "--label", "Old", "--kind", "setup_token"])
    assert error.value.code == 2


def test_admin_subscription_token_refused_before_file_or_database(tmp_path):
    from types import SimpleNamespace
    from typing import Any, cast
    from uuid import uuid4

    def unexpected_write():
        pytest.fail("unexpected credential write")

    engine = cast(Any, SimpleNamespace(begin=unexpected_write))
    marker = "sk-ant-" + "oat01-" + uuid4().hex * 2
    with pytest.raises(OwnerError, match="invalid token"):
        add_account(engine, tmp_path, "anthropic", "Old", lambda: marker)
    assert not (tmp_path / "runtime/accounts").exists()
