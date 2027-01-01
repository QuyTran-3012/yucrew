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
from tests.secret_scan import database_rows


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
    assert read_token(tmp_path, credential_ref(project, "default")) == secret


@pytest.mark.parametrize("direction", ("project-to-bootstrap", "bootstrap-to-project"))
def test_sealed_draft_cannot_be_rebound_across_project_scope(engine, db, tmp_path, member_project, direction):
    project, box, _ = draft(engine, tmp_path, member_project)
    if direction == "project-to-bootstrap":
        identity = "draft"
        with engine.begin() as conn:
            conn.execute(
                DRAFT.update()
                .where(DRAFT.c.id == identity)
                .values(project_id=None, profile_ref="bootstrap", purpose="bootstrap_save")
            )
    else:
        identity = "bootstrap-draft"
        with engine.begin() as conn:
            github_token.create(
                conn,
                None,
                "bootstrap",
                identity,
                "synthetic-secret",
                True,
                False,
                False,
                purpose="bootstrap_save",
            )
            conn.execute(
                DRAFT.update()
                .where(DRAFT.c.id == identity)
                .values(project_id=project, profile_ref="unused", purpose="save", profile_revision=None)
            )
    assert github_token.run_check(engine, tmp_path, box, identity, "worker", mode="simulated")
    with engine.connect() as conn:
        row = conn.execute(select(DRAFT).where(DRAFT.c.id == identity)).mappings().one()
        assert row["state"] == "failed"
        assert row["result_code"] == "invalid_token"
        assert row["ciphertext"] is None and row["key_id"] is None


def test_bootstrap_reconciles_crash_after_file_write_before_row_update(engine, db, tmp_path, monkeypatch):
    from aegisflow.db import tables as t

    box = WorkerBox(engine, tmp_path)
    secret = "github_" + "pat_" + uuid4().hex
    with engine.begin() as conn:
        github_token.create(
            conn,
            None,
            "bootstrap",
            "bootstrap-crash",
            secret,
            True,
            True,
            False,
            purpose="bootstrap_save",
        )
    original_insert = github_token.insert

    def crash_on_metadata(table):
        if table is t.bootstrap_token:
            raise SystemExit("simulated crash")
        return original_insert(table)

    monkeypatch.setattr(github_token, "insert", crash_on_metadata)
    with pytest.raises(SystemExit):
        github_token.run_check(engine, tmp_path, box, "bootstrap-crash", "worker", mode="simulated")
    assert read_token(tmp_path, "bootstrap") == secret
    assert secret not in database_rows(engine)
    monkeypatch.setattr(github_token, "insert", original_insert)
    assert github_token.run_check(engine, tmp_path, box, "bootstrap-crash", "restarted", mode="simulated")
    with engine.connect() as conn:
        draft_row = conn.execute(select(DRAFT).where(DRAFT.c.id == "bootstrap-crash")).mappings().one()
        metadata = conn.execute(select(t.bootstrap_token)).mappings().one()
        assert draft_row["state"] == "saved" and draft_row["ciphertext"] is None
        assert metadata["stored"] is True and metadata["result_code"] == "simulated"
        assert secret not in str(draft_row) + str(metadata) + str(conn.execute(select(audit_log)).all())
    assert secret not in database_rows(engine)


def test_bootstrap_draft_waits_while_creation_holds_credential_lock(engine, db, tmp_path):
    from aegisflow.delivery.token_lock import profile_lock

    box = WorkerBox(engine, tmp_path)
    with engine.begin() as conn:
        github_token.create(
            conn,
            None,
            "bootstrap",
            "replace-draft",
            "github" + "_pat_" + "x" * 30,
            True,
            True,
            False,
            purpose="bootstrap_save",
        )
    with profile_lock(engine, github_token.BOOTSTRAP_OWNER, "bootstrap", wait=True):
        assert not github_token.run_check(engine, tmp_path, box, "replace-draft", "worker", mode="simulated")
    with engine.connect() as conn:
        assert conn.scalar(select(DRAFT.c.state).where(DRAFT.c.id == "replace-draft")) == "pending"
    assert github_token.run_check(engine, tmp_path, box, "replace-draft", "restarted", mode="simulated")


def test_bootstrap_real_check_reports_missing_repository_permission(engine, db, tmp_path):
    from aegisflow.db import tables as t

    box = WorkerBox(engine, tmp_path)
    secret = "github_" + "pat_" + uuid4().hex
    with engine.begin() as conn:
        github_token.create(
            conn,
            None,
            "bootstrap",
            "permission-draft",
            secret,
            True,
            True,
            False,
            purpose="bootstrap_save",
        )
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json={"login": "owner"}, headers={"x-oauth-scopes": "gist"})
        )
    ) as client:
        assert github_token.run_check(
            engine, tmp_path, box, "permission-draft", "worker", mode="real", client=client
        )
    with engine.connect() as conn:
        row = conn.execute(select(DRAFT).where(DRAFT.c.id == "permission-draft")).mappings().one()
        assert row["state"] == "failed" and row["result_code"] == "missing_repo"
        assert secret not in str(row) + str(conn.execute(select(t.bootstrap_token)).all())
    assert secret not in database_rows(engine)
    assert not (tmp_path / "github/bootstrap/token").exists()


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


def test_worker_settles_profiles_when_no_token_is_stored(engine, db, tmp_path, member_project):
    """Mọi dòng NULL thì Postgres suy ra kiểu text: worker từng hỏng ở câu này mỗi giây."""
    from aegisflow.admin.profiles import grant_profile

    project = member_project("no-token")
    for ref in ("default", "second"):
        grant_profile(engine, project, ref, can_read=True, can_push=True, can_open_pr=True)
    assert reconcile_stored(engine, tmp_path) == 2
    with engine.connect() as conn:
        for row in conn.execute(select(repository_profile)).mappings():
            assert row["token_stored"] is False and row["token_stored_at"] is None
            assert row["token_result"] == "not_checked"
    assert reconcile_stored(engine, tmp_path) == 0


def test_real_mode_rechecks_stored_simulated_token_and_keeps_refusal(
    engine, db, tmp_path, member_project, monkeypatch
):
    from sqlalchemy import insert, update

    from aegisflow.admin.profiles import grant_profile
    from aegisflow.db.tables import repository_binding
    from aegisflow.delivery.credentials import credential_ref

    project = member_project("stored-token-real-check")
    grant_profile(engine, project, "default", can_read=True, can_push=True, can_open_pr=True)
    save_token(tmp_path, credential_ref(project, "default"), "github_" + "pat_" + uuid4().hex)
    with engine.begin() as conn:
        conn.execute(
            update(repository_profile)
            .where(repository_profile.c.project_id == project)
            .values(token_stored=True, token_result="simulated")
        )
    calls = []

    def refused(row, token, mode, client):
        calls.append((row["project_id"], row["ref"], bool(token), mode, client))
        return "missing_can_push"

    monkeypatch.setattr(github_token, "_checked", refused)
    # Chưa nối repo: không hỏi GitHub, không quay vòng, kết quả giữ nguyên.
    assert github_token.recheck_stored(engine, tmp_path, client="fake-client") is False and calls == []
    with engine.begin() as conn:
        conn.execute(
            insert(repository_binding).values(
                project_id=project,
                id="bound",
                url="https://github.com/example/repo",
                identity="bound",
                default_branch="main",
                profile_ref="default",
                permissions={},
                permission_revision=1,
                epoch=0,
                revision=1,
                status="ready",
            )
        )
    assert github_token.recheck_stored(engine, tmp_path, client="fake-client")
    assert calls == [(project, "default", True, "real", "fake-client")]
    with engine.connect() as conn:
        row = conn.execute(select(repository_profile)).mappings().one()
        assert row["token_stored"] is True
        assert row["token_result"] == "missing_can_push"
        assert row["token_checked_at"] is not None
    assert github_token.recheck_stored(engine, tmp_path, client="fake-client") is False


def test_bootstrap_fine_grained_token_is_kept_and_a_bad_one_leaves_it(engine, db, tmp_path):
    from aegisflow.db import tables as t
    from aegisflow.delivery.credentials import read_token

    box = WorkerBox(engine, tmp_path)
    good, bad = ("github_" + "pat_" + uuid4().hex for _ in range(2))

    def check(identity, secret, response):
        with engine.begin() as conn:
            github_token.create(
                conn, None, "bootstrap", identity, secret, True, True, False, purpose="bootstrap_save"
            )
        with httpx.Client(transport=httpx.MockTransport(lambda _: response)) as client:
            assert github_token.run_check(
                engine, tmp_path, box, identity, "worker", mode="real", client=client
            )
        with engine.connect() as conn:
            draft = conn.execute(select(DRAFT.c.state, DRAFT.c.result_code).where(DRAFT.c.id == identity))
            return tuple(draft.one()), dict(conn.execute(select(t.bootstrap_token)).mappings().one())

    # GitHub không gửi x-oauth-scopes cho token fine-grained.
    draft, kept = check("fine", good, httpx.Response(200, json={"login": "owner"}))
    assert draft == ("saved", "checked")
    assert (kept["stored"], kept["result_code"], kept["permissions"]) == (True, "checked", None)
    draft, after = check("bad", bad, httpx.Response(401, json={}))
    assert draft == ("failed", "no_access")
    assert after == kept
    assert read_token(tmp_path, "bootstrap") == good
