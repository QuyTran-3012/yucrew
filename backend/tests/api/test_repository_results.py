from datetime import UTC, datetime

import pytest
from sqlalchemy import insert, select

from aegisflow.api.repository_results import GitResult, complete_operation
from aegisflow.contracts.repositories import RepositoryPermissions
from aegisflow.db.tables import repository_binding as binding
from aegisflow.db.tables import repository_operation as operation

NOW = datetime(2026, 1, 1, tzinfo=UTC)
PERMISSIONS = RepositoryPermissions(can_read=True, can_push=False, can_open_pr=False)


def seed(engine, project_id, repository_id, action="clone", epoch=0, previous="registered"):
    with engine.begin() as conn:
        conn.execute(
            insert(operation).values(
                project_id=project_id,
                id="operation",
                repository_id=repository_id,
                action=action,
                status="running",
                epoch=epoch,
                previous_status=previous,
            )
        )


def finish(engine, project_id, result):
    with engine.begin() as conn:
        complete_operation(conn, project_id, "operation", result, now=NOW)
        return conn.execute(select(binding).where(binding.c.project_id == project_id)).one(), conn.execute(
            select(operation).where(operation.c.project_id == project_id)
        ).one()


def test_success_and_idempotent_completion(engine, make_project, bind_repository):
    project = make_project("one")
    repo = bind_repository(project, status="cloning", clone_path=None)
    seed(engine, project, repo)
    result = GitResult(ok=True, github_repo_id=42, remote_sha="a" * 40, permissions=PERMISSIONS)
    row, op = finish(engine, project, result)
    assert (row.status, row.clone_path, row.revision, op.status) == (
        "ready",
        f"clones/{repo}",
        2,
        "succeeded",
    )
    again, _ = finish(engine, project, result)
    assert again.revision == 2


def test_clone_queues_one_code_graph(engine, make_project, bind_repository):
    from sqlalchemy import text

    project = make_project("one")
    repo = bind_repository(project, status="cloning", clone_path=None)
    seed(engine, project, repo)
    result = GitResult(ok=True, github_repo_id=42, remote_sha="a" * 40, permissions=PERMISSIONS)
    finish(engine, project, result)
    finish(engine, project, result)
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT commit_sha, reason, state FROM code_graph "
                "WHERE project_id = :project AND repository_id = :repo"
            ),
            {"project": project, "repo": repo},
        ).all()
    assert rows == [("a" * 40, "connected", "queued")]


def test_result_with_an_old_epoch_is_not_applied(engine, make_project, bind_repository):
    project = make_project("one")
    repo = bind_repository(project, status="syncing", epoch=1)
    seed(engine, project, repo, action="sync", previous="ready")
    row, op = finish(engine, project, GitResult(ok=True, github_repo_id=42, permissions=PERMISSIONS))
    assert (row.status, row.github_repo_id, row.revision, op.error_code) == ("ready", None, 2, "stale_epoch")


def test_denied_read(engine, make_project, bind_repository):
    project = make_project("one")
    repo = bind_repository(project, status="checking")
    seed(engine, project, repo, action="check-access", previous="ready")
    row, op = finish(engine, project, GitResult(ok=True, permissions=RepositoryPermissions(can_read=False)))
    assert (row.status, row.error_code, row.epoch, op.retry_eligible) == (
        "permission_denied",
        "read_required",
        1,
        True,
    )


def test_renamed_remote_with_a_bound_repo_id_conflicts(engine, make_project, bind_repository):
    first, second = make_project("one"), make_project("two")
    bind_repository(first, github_repo_id=42)
    repo = bind_repository(second, status="checking")
    seed(engine, second, repo, action="check-access", previous="ready")
    row, op = finish(engine, second, GitResult(ok=True, github_repo_id=42, permissions=PERMISSIONS))
    assert (row.status, row.github_repo_id, op.error_code) == (
        "permission_denied",
        None,
        "repository_already_bound",
    )


def test_unknown_operation(engine, make_project):
    project = make_project("one")
    with engine.begin() as conn, pytest.raises(LookupError):
        complete_operation(conn, project, "missing", GitResult(ok=False), now=NOW)


def test_repository_reason_holds_a_share_lock(engine, make_project, bind_repository):
    from sqlalchemy import text, update
    from sqlalchemy.exc import OperationalError

    from aegisflow.api.requests import repository_reason

    project = make_project("one")
    bind_repository(project)
    with engine.begin() as first:
        assert repository_reason(first, project, False) is None
        with pytest.raises(OperationalError), engine.begin() as second:
            second.execute(text("SET LOCAL lock_timeout = '100ms'"))
            second.execute(update(binding).where(binding.c.project_id == project).values(status="archived"))


@pytest.mark.parametrize(
    "action,previous,expected", [("check-access", "sync_failed", "sync_failed"), ("sync", "ready", "ready")]
)
def test_success_statuses(engine, make_project, bind_repository, action, previous, expected):
    project = make_project("one")
    repo = bind_repository(project, status="checking" if action == "check-access" else "syncing")
    seed(engine, project, repo, action=action, previous=previous)
    row, op = finish(
        engine, project, GitResult(ok=True, github_repo_id=42, remote_sha="b" * 40, permissions=PERMISSIONS)
    )
    assert (row.status, row.permission_revision, row.check_source, op.status) == (
        expected,
        2,
        "worker",
        "succeeded",
    )
    if action == "sync":
        assert row.context_stale
        from aegisflow.db.tables import code_graph

        with engine.connect() as conn:
            graph = conn.execute(select(code_graph)).one()
            assert (graph.commit_sha, graph.reason, graph.state) == ("b" * 40, "base_moved", "queued")


@pytest.mark.parametrize(
    "action,previous,expected",
    [
        ("clone", "registered", "clone_failed"),
        ("sync", "ready", "sync_failed"),
        ("check-access", "ready", "ready"),
    ],
)
def test_failed_operations(engine, make_project, bind_repository, action, previous, expected):
    project = make_project("one")
    repo = bind_repository(project, status="checking")
    seed(engine, project, repo, action=action, previous=previous)
    row, op = finish(engine, project, GitResult(ok=False, error_code="unavailable", permissions=PERMISSIONS))
    assert (row.status, row.error_code, op.status, op.error_code, op.retry_eligible) == (
        expected,
        None if action == "check-access" else expected,
        "failed",
        "unavailable",
        True,
    )


def test_changed_identity(engine, make_project, bind_repository):
    project = make_project("one")
    repo = bind_repository(project, status="checking", github_repo_id=41)
    seed(engine, project, repo, action="check-access", previous="ready")
    row, op = finish(engine, project, GitResult(ok=True, github_repo_id=42, permissions=PERMISSIONS))
    assert (row.status, row.github_repo_id, op.error_code) == (
        "permission_denied",
        41,
        "repository_identity_changed",
    )


def test_completion_event_once(engine, make_project, bind_repository):
    from sqlalchemy import func

    from aegisflow.db.tables import event

    project = make_project("one")
    repo = bind_repository(project, status="checking")
    seed(engine, project, repo, action="check-access", previous="ready")
    result = GitResult(ok=True, permissions=PERMISSIONS)
    finish(engine, project, result)
    finish(engine, project, result)
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(event)) == 1
        ev = conn.execute(select(event)).one()
        assert ev.actor_id is None
        assert ev.payload == {
            "actor": "worker",
            "at": NOW.isoformat(),
            "action": "check-access",
            "repositoryId": repo,
            "operationId": "operation",
            "status": "succeeded",
        }


def test_archive_and_create_request_race_has_one_winner(client, signed_in, member_project, bind_repository):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from aegisflow.db.engine import etag_of

    for index in range(20):
        project = member_project(f"project-{index}")
        repo = bind_repository(project)
        barrier = Barrier(2)

        def archive(barrier=barrier, project=project, repo=repo):
            barrier.wait()
            return client.post(
                f"/api/v1/projects/{project}/repositories/{repo}/archive",
                json={"revision": 1},
                headers=signed_in | {"Idempotency-Key": "archive", "If-Match": etag_of(repo, 1)},
            )

        def create(barrier=barrier, project=project):
            barrier.wait()
            return client.post(
                f"/api/v1/projects/{project}/requests",
                json={"title": "Request", "workflow": "feature", "touchesUi": False},
                headers=signed_in | {"Idempotency-Key": "create"},
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            a, b = pool.submit(archive), pool.submit(create)
            archived, created = a.result(timeout=10), b.result(timeout=10)
        assert (archived.status_code == 200) != (created.status_code == 201)
        assert archived.status_code in (200, 422) and created.status_code in (201, 422)


def test_archive_and_resume_draft_race(client, signed_in, member_project, bind_repository, make_request):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from aegisflow.db.engine import etag_of

    for index in range(20):
        project = member_project(f"project-{index}")
        repo = bind_repository(project)
        request_id = make_request(project, draft=True)
        barrier = Barrier(2)

        def archive(barrier=barrier, project=project, repo=repo):
            barrier.wait()
            return client.post(
                f"/api/v1/projects/{project}/repositories/{repo}/archive",
                json={"revision": 1},
                headers=signed_in | {"Idempotency-Key": "archive", "If-Match": etag_of(repo, 1)},
            )

        def resume(barrier=barrier, project=project, request_id=request_id):
            barrier.wait()
            return client.post(
                f"/api/v1/projects/{project}/requests/{request_id}/resume",
                json={"revision": 1},
                headers=signed_in | {"Idempotency-Key": "resume", "If-Match": etag_of(request_id, 1)},
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            a, b = pool.submit(archive), pool.submit(resume)
            archived, resumed = a.result(timeout=10), b.result(timeout=10)
        assert archived.status_code == 422 and archived.json()["reasons"] == ["active_requests"]
        assert resumed.status_code == 200


def test_failed_result_does_not_set_identity(engine, make_project, bind_repository):
    project = make_project("one")
    repo = bind_repository(project, status="cloning")
    seed(engine, project, repo)
    row, _ = finish(
        engine,
        project,
        GitResult(ok=False, error_code="unavailable", github_repo_id=42, permissions=PERMISSIONS),
    )
    assert row.github_repo_id is None


def test_resume_error_precedence(client, signed_in, member_project, bind_repository, make_request):
    from aegisflow.db.engine import etag_of

    project = member_project("one")
    bind_repository(project, status="disabled")
    draft = make_request(project, draft=True)
    terminal = make_request(project, draft=True, status="cancelled")
    base = f"/api/v1/projects/{project}/requests"

    def post(request_id, key, match=None):
        headers = signed_in | {"Idempotency-Key": key}
        if match is not None:
            headers |= {"If-Match": etag_of(request_id, match)}
        return client.post(f"{base}/{request_id}/resume", json={"revision": 1}, headers=headers)

    assert post("missing", "missing", 1).status_code == 404
    assert post(draft, "missing-version").status_code == 428
    assert post(draft, "old-version", 2).status_code == 412
    response = post(terminal, "terminal", 1)
    assert response.status_code == 422 and response.json()["reasons"] == ["not_applicable"]
    response = post(draft, "blocked", 1)
    assert response.status_code == 422 and response.json()["reasons"] == ["repository_disabled"]


READABLE = {"can_read": True, "can_push": None, "can_open_pr": None}


@pytest.mark.parametrize(
    "action,result,status",
    [
        ("clone", GitResult(ok=False, error_code="unavailable"), "clone_failed"),
        ("sync", GitResult(ok=False, error_code="unavailable"), "sync_failed"),
        ("sync", GitResult(ok=True, github_repo_id=42, permissions=PERMISSIONS), "permission_denied"),
    ],
)
def test_failure_survives_disable_and_enable(
    client, signed_in, engine, member_project, bind_repository, action, result, status
):
    from aegisflow.db.engine import etag_of

    project = member_project("one")
    repo = bind_repository(project, status="cloning", github_repo_id=41, permissions=READABLE)
    seed(engine, project, repo, action=action, previous="ready")
    row, _ = finish(engine, project, result)
    assert row.status == status
    for step in ("disable", "enable"):
        response = client.post(
            f"/api/v1/projects/{project}/repositories/{repo}/{step}",
            json={"revision": row.revision},
            headers=signed_in | {"Idempotency-Key": step, "If-Match": etag_of(repo, row.revision)},
        )
        assert response.status_code == 200
        with engine.connect() as conn:
            row = conn.execute(select(binding)).one()
    assert row.status == status


def test_identity_error_blocks_new_requests(engine, make_project, bind_repository):
    from aegisflow.api.requests import repository_reason

    project = make_project("one")
    repo = bind_repository(project, status="syncing", github_repo_id=41, permissions=READABLE)
    seed(engine, project, repo, action="sync", previous="ready")
    row, _ = finish(engine, project, GitResult(ok=True, github_repo_id=42, permissions=PERMISSIONS))
    assert (row.permissions["can_read"], row.permission_revision, row.epoch) == (None, 2, 1)
    with engine.begin() as conn:
        assert repository_reason(conn, project, False) == "read_required"


@pytest.mark.parametrize("action", ["sync", "check-access"])
def test_unmeasured_failure_keeps_known_permissions(engine, make_project, bind_repository, action):
    project = make_project("one")
    repo = bind_repository(project, status="syncing", permissions=READABLE)
    seed(engine, project, repo, action=action, previous="ready")
    row, op = finish(engine, project, GitResult(ok=False))
    assert (row.permissions, row.permission_revision, row.checked_at) == (READABLE, 1, None)
    assert op.error_code == f"{action.replace('-', '_')}_failed"
