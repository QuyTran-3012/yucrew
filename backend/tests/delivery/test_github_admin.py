import getpass

import pytest
from sqlalchemy import insert, select

from aegisflow.admin import cli
from aegisflow.db.tables import audit_log, repository_profile
from aegisflow.delivery.credentials import credential_ref
from tests.api.conftest import *  # noqa: F403


def _token() -> str:
    return "github_pat_" + ("x" * 30)


def test_github_token_set_and_remove_use_project_profile_and_audit(
    monkeypatch, capsys, engine, db, database_url, tmp_path, member_project
):
    project = member_project("github-token")
    ref = "default"
    with engine.begin() as conn:
        conn.execute(insert(repository_profile).values(project_id=project, ref=ref))
    monkeypatch.setenv("YUCREW_DATABASE_URL", database_url)
    monkeypatch.setenv("YUCREW_DATA_DIR", str(tmp_path))
    token = _token()
    answers = iter((token, token))
    monkeypatch.setattr(getpass, "getpass", lambda _: next(answers))

    assert cli.main(["github-token-set", "--project", project, "--ref", ref]) == 0
    output = capsys.readouterr()
    path = tmp_path / "github" / credential_ref(project, ref) / "token"
    assert path.read_text() == token
    assert token not in output.out + output.err + str(db.execute(select(audit_log)).all())
    assert db.execute(select(audit_log.c.action).where(audit_log.c.action == "github.token.set")).one()

    assert cli.main(["github-token-remove", "--project", project, "--ref", ref]) == 0
    assert not path.exists()
    assert db.execute(select(audit_log.c.action).where(audit_log.c.action == "github.token.remove")).one()


def test_backup_ignores_github_tokens_and_clones(monkeypatch, settings, tmp_path):
    from aegisflow.admin.backup import create_backup, verify_backup

    github = settings.data_dir / "github" / "profile"
    clones = settings.data_dir / "clones" / "repo"
    github.mkdir(parents=True)
    clones.mkdir(parents=True)
    (github / "token").write_text(_token())
    (clones / "HEAD").write_text("private")

    monkeypatch.setattr(
        "aegisflow.admin.backup._run_dump", lambda _url, _snapshot, path: path.write_bytes(b"dump")
    )
    bundle = create_backup(settings, tmp_path / "backups")
    assert verify_backup(bundle).ok
    assert not (bundle / "github").exists()
    assert not (bundle / "clones").exists()
    assert (github / "token").exists()
    assert (clones / "HEAD").exists()


def test_bootstrap_token_hidden_input(monkeypatch, capsys, engine, db, database_url, tmp_path, owner):
    monkeypatch.setenv("YUCREW_DATABASE_URL", database_url)
    monkeypatch.setenv("YUCREW_DATA_DIR", str(tmp_path))
    token = _token()
    answers = iter((token, token))
    monkeypatch.setattr(getpass, "getpass", lambda _: next(answers))
    assert cli.main(["github-bootstrap-token-set"]) == 0
    assert (tmp_path / "github/bootstrap/token").read_text() == token
    output = capsys.readouterr()
    assert token not in output.out + output.err + str(db.execute(select(audit_log)).all())


def test_admin_failed_audit_preserves_previous_token(monkeypatch, engine, db, tmp_path, member_project):
    from aegisflow.admin import github
    from aegisflow.delivery.credentials import read_token, save_token

    project = member_project("token-audit")
    ref = "default"
    with engine.begin() as conn:
        conn.execute(insert(repository_profile).values(project_id=project, ref=ref))
    credential = credential_ref(project, ref)
    old = "github_" + "pat_" + "a" * 30
    new = "github_" + "pat_" + "b" * 30
    save_token(tmp_path, credential, old)

    def reject(_table):
        raise RuntimeError("audit unavailable")

    monkeypatch.setattr(github, "insert", reject)
    with pytest.raises(RuntimeError, match="audit unavailable"):
        github.set_token(engine, tmp_path, project, ref, lambda: new)
    assert read_token(tmp_path, credential) == old


def test_backup_excludes_github_token_draft_data(monkeypatch, tmp_path):
    from aegisflow.admin import backup

    commands = []
    destination = tmp_path / "dump"
    destination.write_bytes(b"dump")
    monkeypatch.setattr(backup, "run_tool", lambda command, _url: commands.append(command) or True)
    backup._run_dump("postgresql://aegisflow@localhost/aegisflow_test", "snapshot", destination)
    assert "--exclude-table-data=public.github_token_draft" in commands[0]


def test_backup_excludes_github_draft_and_restore_forgets_status(
    engine, db, tmp_path, member_project, settings
):
    from uuid import uuid4

    from sqlalchemy import func

    from aegisflow.admin import backup
    from aegisflow.db.tables import github_token_draft
    from aegisflow.delivery import github_token
    from aegisflow.runtime.sealed_box import WorkerBox

    project = member_project("github-backup")
    WorkerBox(engine, settings.data_dir)
    secret = "github_" + "pat_" + uuid4().hex
    with engine.begin() as conn:
        conn.execute(insert(repository_profile).values(project_id=project, ref="default", token_stored=True))
        github_token.create(conn, project, "default", "draft", secret, True, True, True)
        cipher = conn.scalar(select(github_token_draft.c.ciphertext))
    bundle = backup.create_backup(settings, tmp_path / "backups")
    plain = tmp_path / "dump.sql"
    _, parsed = backup.safe_database_url(settings.database_url)
    assert backup.run_tool(["pg_restore", "--file", str(plain), str(bundle / "database.dump")], parsed)
    exported = plain.read_bytes()
    absent = secret.encode() not in exported and cipher.hex().encode() not in exported
    assert absent
    with engine.begin() as conn:
        github_token.invalidate_restored_tokens(conn)
        assert conn.scalar(select(func.count()).select_from(github_token_draft)) == 0
        assert conn.scalar(select(repository_profile.c.token_stored)) is False
