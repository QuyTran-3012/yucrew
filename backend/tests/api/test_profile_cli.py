import pytest
from sqlalchemy import select

from aegisflow.admin.cli import main
from aegisflow.db.tables import audit_log, repository_binding, repository_profile


@pytest.fixture
def environment(monkeypatch, database_url, tmp_path):
    monkeypatch.setenv("YUCREW_DATABASE_URL", database_url)
    monkeypatch.setenv("YUCREW_DATA_DIR", str(tmp_path))


def test_profile_grant_updates_binding(environment, engine, owner, member_project, bind_repository):
    project = member_project("project")
    repo = bind_repository(project)
    assert main(["profile-grant", "--project", project, "--ref", repo, "--read"]) == 0
    with engine.connect() as conn:
        profile = conn.execute(select(repository_profile).where(repository_profile.c.ref == repo)).one()
        row = conn.execute(select(repository_binding).where(repository_binding.c.id == repo)).one()
        audit = conn.execute(select(audit_log).where(audit_log.c.action == "profile.grant")).one()
    assert (profile.can_read, profile.can_push, profile.can_open_pr) == (True, False, False)
    assert (row.permission_revision, row.epoch, row.revision) == (2, 1, 2)
    assert row.permissions == {"can_read": None, "can_push": None, "can_open_pr": None}
    assert audit.detail == {"ref": repo, "can_read": True, "can_push": False, "can_open_pr": False}


@pytest.mark.parametrize("ref", [" ", "x" * 101, "a\nb"])
def test_invalid_ref(environment, owner, member_project, ref):
    assert main(["profile-grant", "--project", member_project("project"), "--ref", ref]) == 2


def test_unknown_project_and_no_owner(environment, db, owner):
    assert main(["profile-grant", "--project", "missing", "--ref", "profile"]) == 2


def test_no_owner(environment, make_project):
    assert main(["profile-grant", "--project", make_project("project"), "--ref", "profile"]) == 3


def test_create_and_repeat_profile(environment, engine, owner, member_project):
    project = member_project("project")
    arguments = ["profile-grant", "--project", project, "--ref", "profile", "--push", "--open-pr"]
    assert main(arguments) == 0
    assert main(arguments) == 0
    with engine.connect() as conn:
        row = conn.execute(select(repository_profile).where(repository_profile.c.project_id == project)).one()
    assert (row.can_read, row.can_push, row.can_open_pr) == (False, True, True)
