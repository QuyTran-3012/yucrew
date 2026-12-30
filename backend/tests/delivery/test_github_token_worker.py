from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from aegisflow.db.tables import audit_log, repository_profile
from aegisflow.db.tables import github_token_draft as DRAFT
from aegisflow.delivery import github_token
from aegisflow.delivery.credentials import credential_ref, read_token, save_token
from aegisflow.delivery.github_token import reconcile_stored
from aegisflow.runtime.sealed_box import WorkerBox
from tests.api.conftest import *  # noqa: F403


def draft(engine, tmp_path, member_project, **kwargs):
    project = member_project("token-worker")
    box = WorkerBox(engine, tmp_path)
    secret = "github_" + "pat_" + uuid4().hex
    with engine.begin() as conn:
        github_token.create(
            conn,
            project,
            "default",
            "draft",
            secret,
            True,
            True,
            True,
            repository_url="https://github.com/example/repo",
            **kwargs,
        )
    return project, box, secret


def transport(*, read=True, push=True, pr=True, status=200):
    def handle(request):
        if request.url.path.endswith("/pulls"):
            return httpx.Response(200 if pr else 403, json=[])
        return httpx.Response(
            status,
            json={
                "id": 1,
                "default_branch": "main",
                "private": True,
                "archived": False,
                "permissions": {"pull": read, "push": push},
            },
        )

    return httpx.Client(transport=httpx.MockTransport(handle))


@pytest.mark.parametrize(
    "code,options",
    [
        ("checked", {}),
        ("missing_can_read", {"read": False}),
        ("missing_can_push", {"push": False}),
        ("missing_can_open_pr", {"pr": False}),
        ("no_access", {"status": 404}),
    ],
)
def test_worker_checks_permissions_and_preserves_old_on_failure(
    engine, db, tmp_path, member_project, caplog, code, options
):
    project, box, secret = draft(engine, tmp_path, member_project)
    old = "github_" + "pat_" + uuid4().hex
    ref = credential_ref(project, "default")
    save_token(tmp_path, ref, old)
    with transport(**options) as client:
        assert github_token.run_check(engine, tmp_path, box, "draft", "worker", mode="real", client=client)
    matches = read_token(tmp_path, ref) == secret
    assert matches is (code == "checked")
    if code != "checked":
        matches = read_token(tmp_path, ref) == old
        assert matches
    with engine.connect() as conn:
        row = conn.execute(select(DRAFT)).mappings().one()
        assert row["result_code"] == code
        assert row["state"] == ("saved" if code == "checked" else "failed")
        assert row["ciphertext"] is None and row["key_id"] is None
        assert secret not in str(conn.execute(select(audit_log)).all()) + str(row) + caplog.text


def test_wrong_shape_and_simulation_never_call_github(engine, db, tmp_path, member_project):
    project, box, secret = draft(engine, tmp_path, member_project)
    with httpx.Client(transport=httpx.MockTransport(lambda _: pytest.fail("network called"))) as client:
        assert github_token.run_check(
            engine, tmp_path, box, "draft", "worker", mode="simulated", client=client
        )
    with engine.connect() as conn:
        assert conn.scalar(select(DRAFT.c.result_code)) == "simulated"
    matches = read_token(tmp_path, credential_ref(project, "default")) == secret
    assert matches
    with engine.begin() as conn:
        github_token.create(
            conn,
            project,
            "default",
            "bad",
            "bad-shape",
            True,
            True,
            True,
            repository_url="https://github.com/example/repo",
        )
    assert github_token.run_check(engine, tmp_path, box, "bad", "worker", mode="simulated")
    with engine.connect() as conn:
        row = conn.execute(select(DRAFT).where(DRAFT.c.id == "bad")).mappings().one()
        assert row["result_code"] == "invalid_token" and row["ciphertext"] is None
    matches = read_token(tmp_path, credential_ref(project, "default")) == secret
    assert matches


def test_recovers_after_file_written_before_profile_record(engine, db, tmp_path, member_project, monkeypatch):
    project, box, secret = draft(engine, tmp_path, member_project)
    original = github_token.grant_profile

    def killed(*args, **kwargs):
        raise SystemExit("killed")

    monkeypatch.setattr(github_token, "grant_profile", killed)
    with pytest.raises(SystemExit):
        github_token.run_check(engine, tmp_path, box, "draft", "worker", mode="simulated")
    matches = read_token(tmp_path, credential_ref(project, "default")) == secret
    assert matches
    monkeypatch.setattr(github_token, "grant_profile", original)
    assert github_token.run_check(engine, tmp_path, box, "draft", "restarted", mode="simulated")
    with engine.connect() as conn:
        assert conn.scalar(select(repository_profile.c.can_push)) is True
        row = conn.execute(select(DRAFT)).mappings().one()
        assert row["state"] == "saved" and row["ciphertext"] is None


def test_profile_lock_refuses_remove_during_push(engine, db, tmp_path, member_project):
    from aegisflow.admin import github
    from aegisflow.admin.owner import OwnerError
    from aegisflow.db.tables import repository_binding
    from aegisflow.delivery.locks import repository_lock

    project, box, secret = draft(engine, tmp_path, member_project)
    github_token.run_check(engine, tmp_path, box, "draft", "worker", mode="simulated")
    with engine.begin() as conn:
        conn.execute(
            repository_binding.insert().values(
                project_id=project,
                id="repo",
                url="https://github.com/example/repo",
                identity="github.com/example/repo",
                default_branch="main",
                profile_ref="default",
                permissions={},
                permission_revision=1,
                epoch=1,
                revision=1,
                status="ready",
                context_stale=False,
                graphify_stale=False,
            )
        )
    with repository_lock(engine, "repo") as acquired:
        assert acquired
        with pytest.raises(OwnerError, match="profile_busy"):
            github.remove_token(engine, tmp_path, project, "default")
    matches = read_token(tmp_path, credential_ref(project, "default")) == secret
    assert matches
    github.remove_token(engine, tmp_path, project, "default")
    assert not (tmp_path / "github" / credential_ref(project, "default") / "token").exists()


def _killed_worker(url, folder):
    import os
    from pathlib import Path

    from aegisflow.db.engine import make_engine

    child_engine = make_engine(url)
    box = WorkerBox(child_engine, Path(folder))

    def stop(*args, **kwargs):
        os._exit(31)

    github_token.grant_profile = stop
    github_token.run_check(child_engine, Path(folder), box, "draft", "child", mode="simulated")


def test_process_death_is_reconciled_without_github(engine, db, tmp_path, member_project, database_url):
    import multiprocessing

    project, box, secret = draft(engine, tmp_path, member_project)
    child = multiprocessing.get_context("spawn").Process(
        target=_killed_worker, args=(database_url, str(tmp_path))
    )
    child.start()
    child.join(20)
    try:
        assert child.exitcode == 31
        matches = read_token(tmp_path, credential_ref(project, "default")) == secret
        assert matches
        with httpx.Client(
            transport=httpx.MockTransport(lambda _: pytest.fail("rechecked after file write"))
        ) as client:
            assert github_token.run_check(
                engine, tmp_path, box, "draft", "new-worker", mode="real", client=client
            )
        with engine.connect() as conn:
            row = conn.execute(select(DRAFT)).mappings().one()
            assert row["state"] == "saved" and row["ciphertext"] is None and row["key_id"] is None
    finally:
        if child.is_alive():
            child.kill()
            child.join(5)


def test_stale_lease_and_cancel_cannot_write_token(engine, db, tmp_path, member_project, monkeypatch):
    from aegisflow.delivery.github_api import GitHubClient

    project, box, secret = draft(engine, tmp_path, member_project)

    def cancel_in_check(self, remote):
        with engine.begin() as conn:
            row = conn.execute(select(DRAFT)).mappings().one()
            github_token.cancel(conn, "draft", row["revision"])
        raise RuntimeError("untrusted upstream")

    monkeypatch.setattr(GitHubClient, "repository", cancel_in_check)
    with transport() as client:
        github_token.run_check(engine, tmp_path, box, "draft", "worker", mode="real", client=client)
    assert not (tmp_path / "github" / credential_ref(project, "default") / "token").exists()
    with engine.connect() as conn:
        row = conn.execute(select(DRAFT)).mappings().one()
        assert row["state"] == "cancelled" and row["ciphertext"] is None
        assert secret not in str(row)


def test_profile_change_after_submission_refuses_stale_draft(engine, db, tmp_path, member_project):
    from aegisflow.admin.github import set_token
    from aegisflow.admin.profiles import grant_profile

    project = member_project("token-stale")
    box = WorkerBox(engine, tmp_path)
    grant_profile(engine, project, "default", can_read=True, can_push=True, can_open_pr=True)
    proposed = "github_" + "pat_" + uuid4().hex
    newer = "github_" + "pat_" + uuid4().hex
    with engine.begin() as conn:
        github_token.create(conn, project, "default", "draft", proposed, True, True, True)
    set_token(engine, tmp_path, project, "default", lambda: newer)
    github_token.run_check(engine, tmp_path, box, "draft", "worker", mode="simulated")
    matches = read_token(tmp_path, credential_ref(project, "default")) == newer
    assert matches
    with engine.connect() as conn:
        row = conn.execute(select(DRAFT)).mappings().one()
        assert row["state"] == "failed" and row["result_code"] == "stale_profile"
        assert row["ciphertext"] is None and row["key_id"] is None


def test_worker_discovers_existing_admin_file_without_reading_it(
    engine, db, tmp_path, member_project, monkeypatch
):
    from aegisflow.admin.profiles import grant_profile

    project = member_project("existing-token")
    grant_profile(engine, project, "default", can_read=True, can_push=True, can_open_pr=True)
    save_token(tmp_path, credential_ref(project, "default"), "github_" + "pat_" + uuid4().hex)
    monkeypatch.setattr(
        "aegisflow.delivery.credentials.read_token", lambda *_: pytest.fail("read secret for status")
    )
    assert reconcile_stored(engine, tmp_path)
    with engine.connect() as conn:
        row = conn.execute(select(repository_profile)).mappings().one()
        assert row["token_stored"] is True and row["token_stored_at"] is not None
        assert row["token_checked_at"] is None and row["token_result"] == "not_checked"
