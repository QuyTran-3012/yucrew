from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import func, insert, select, update

from aegisflow.db.engine import etag_of
from aegisflow.db.tables import (
    event,
    outbox,
    repository_operation,
    repository_profile,
    request,
)


def test_long_action_returns_202_and_get_never_reissues_it(
    client, signed_in, member_project, bind_repository, engine
):
    project = member_project("actions")
    repo = bind_repository(project)
    with engine.begin() as conn:
        conn.execute(update(repository_profile).where(repository_profile.c.ref == repo).values(can_read=True))
    base = f"/api/v1/projects/{project}"
    path = f"{base}/repositories/{repo}/clone"
    headers = signed_in | {"Idempotency-Key": "clone", "If-Match": etag_of(repo, 1)}
    first = client.post(path, json={"revision": 1}, headers=headers)
    assert first.status_code == 202
    assert client.post(path, json={"revision": 1}, headers=headers).json() == first.json()
    assert client.get(first.json()["status_url"]).status_code == 200
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(repository_operation)) == 1
        assert conn.scalar(select(func.count()).select_from(outbox)) == 1
        assert conn.scalar(select(func.count()).select_from(event)) == 1


def test_failed_sync_exposes_existing_clone_and_can_retry(
    client, signed_in, member_project, bind_repository, engine
):
    project = member_project("sync-retry")
    repo = bind_repository(project, status="sync_failed", clone_path="clones/example", remote_sha="a" * 40)
    with engine.begin() as conn:
        conn.execute(update(repository_profile).where(repository_profile.c.ref == repo).values(can_read=True))
    base = f"/api/v1/projects/{project}/repositories/{repo}"
    view = client.get(base).json()
    assert view["clonePath"] == "clones/example"
    assert view["data"]["remote_sha"] == "a" * 40
    response = client.post(
        base + "/sync",
        json={"revision": 1},
        headers=signed_in | {"Idempotency-Key": "retry", "If-Match": etag_of(repo, 1)},
    )
    assert response.status_code == 202


def test_missing_and_old_versions_are_428_and_412(client, signed_in, member_project, bind_repository):
    project = member_project("versions")
    repo = bind_repository(project)
    path = f"/api/v1/projects/{project}/repositories/{repo}/disable"
    assert (
        client.post(path, json={"revision": 1}, headers=signed_in | {"Idempotency-Key": "a"}).status_code
        == 428
    )
    assert (
        client.post(
            path,
            json={"revision": 1},
            headers=signed_in | {"Idempotency-Key": "b", "If-Match": etag_of(repo, 2)},
        ).status_code
        == 412
    )


def test_archive_with_active_requests_names_their_keys(
    client, signed_in, member_project, bind_repository, make_request
):
    project = member_project("archive")
    repo = bind_repository(project)
    make_request(project)
    result = client.post(
        f"/api/v1/projects/{project}/repositories/{repo}/archive",
        json={"revision": 1},
        headers=signed_in | {"Idempotency-Key": "archive", "If-Match": etag_of(repo, 1)},
    )
    assert result.status_code == 422
    assert result.json()["reasons"] == ["active_requests"]
    assert result.json()["requestKeys"] == ["REQ-001"]


def test_archive_keeps_history_and_frees_the_identity(
    client, signed_in, member_project, bind_repository, engine
):
    project = member_project("archive-history")
    repo = bind_repository(project, identity="https://github.com/example/repo")
    headers = signed_in | {"Idempotency-Key": "archive", "If-Match": etag_of(repo, 1)}
    base = f"/api/v1/projects/{project}"
    response = client.post(f"{base}/repositories/{repo}/archive", json={"revision": 1}, headers=headers)
    assert response.status_code == 200
    op_id = response.json()["value"]["operationId"]
    assert client.get(f"{base}/repositories/{repo}").json()["data"]["status"] == "archived"
    assert client.get(f"{base}/repository-operations/{op_id}").status_code == 200
    with engine.begin() as conn:
        conn.execute(update(repository_profile).where(repository_profile.c.ref == repo).values(can_read=True))
    created = client.post(
        f"{base}/repositories",
        json={"url": "https://github.com/example/repo", "profileRef": repo},
        headers=signed_in | {"Idempotency-Key": "new"},
    )
    assert created.status_code == 201


def test_profile_change_resets_permissions_and_raises_epoch(
    client, signed_in, member_project, bind_repository, engine
):
    project = member_project("profile")
    repo = bind_repository(project)
    with engine.begin() as conn:
        conn.execute(insert(repository_profile).values(project_id=project, ref="other", can_read=True))
    base = f"/api/v1/projects/{project}/repositories/{repo}"
    response = client.post(
        base + "/profile",
        json={"revision": 1, "profileRef": "other"},
        headers=signed_in | {"Idempotency-Key": "profile", "If-Match": etag_of(repo, 1)},
    )
    assert response.status_code == 200
    data = client.get(base).json()["data"]
    assert data["permissions"] == {"can_read": None, "can_push": None, "can_open_pr": None}
    assert (data["revision"], data["permission_revision"], data["epoch"]) == (2, 2, 1)
    assert data["checked_at"] is None and data["check_source"] is None


def test_disable_does_not_stop_running_requests(
    client, signed_in, member_project, bind_repository, make_request, engine
):
    project = member_project("disable")
    repo = bind_repository(project)
    request_id = make_request(project, status="running")
    response = client.post(
        f"/api/v1/projects/{project}/repositories/{repo}/disable",
        json={"revision": 1},
        headers=signed_in | {"Idempotency-Key": "disable", "If-Match": etag_of(repo, 1)},
    )
    assert response.status_code == 200
    with engine.connect() as conn:
        assert conn.scalar(select(request.c.status).where(request.c.id == request_id)) == "running"


def test_two_clones_at_same_revision_have_one_winner(
    client, signed_in, member_project, bind_repository, engine
):
    project = member_project("race")
    repo = bind_repository(project)
    with engine.begin() as conn:
        conn.execute(update(repository_profile).where(repository_profile.c.ref == repo).values(can_read=True))

    def clone(key):
        return client.post(
            f"/api/v1/projects/{project}/repositories/{repo}/clone",
            json={"revision": 1},
            headers=signed_in | {"Idempotency-Key": key, "If-Match": etag_of(repo, 1)},
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(clone, ("a", "b"))) == [202, 412]
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(repository_operation)) == 1


@pytest.mark.parametrize(
    "status,action,reason,new_status",
    [
        ("disabled", "clone", "repository_disabled", None),
        ("disabled", "check-access", "repository_disabled", None),
        ("disabled", "enable", None, "ready"),
        ("ready", "enable", "not_applicable", None),
        ("archived", "disable", "repository_disabled", None),
        ("ready", "disable", None, "disabled"),
        ("ready", "archive", None, "archived"),
        ("ready", "clone", None, "cloning"),
        ("ready", "sync", None, "syncing"),
        ("ready", "check-access", None, "checking"),
        ("clone_failed", "sync", "clone_required", None),
    ],
)
def test_status_action_rules(
    client, signed_in, member_project, bind_repository, engine, status, action, reason, new_status
):
    project = member_project("rules")
    repo = bind_repository(project, status=status)
    with engine.begin() as conn:
        conn.execute(update(repository_profile).where(repository_profile.c.ref == repo).values(can_read=True))
    base = f"/api/v1/projects/{project}/repositories/{repo}"
    result = client.post(
        f"{base}/{action}",
        json={"revision": 1},
        headers=signed_in | {"Idempotency-Key": "rule", "If-Match": etag_of(repo, 1)},
    )
    if reason:
        assert result.status_code == 422 and result.json()["reasons"] == [reason]
    else:
        assert result.status_code in (200, 202)
        assert client.get(base).json()["data"]["status"] == new_status


def test_busy_precedes_action_rules(client, signed_in, member_project, bind_repository, engine):
    project = member_project("busy")
    repo = bind_repository(project, status="disabled")
    with engine.begin() as conn:
        conn.execute(
            insert(repository_operation).values(
                project_id=project, id="busy", repository_id=repo, action="clone", status="running", epoch=0
            )
        )
    base = f"/api/v1/projects/{project}/repositories/{repo}"
    response = client.post(
        base + "/enable",
        json={"revision": 1},
        headers=signed_in | {"Idempotency-Key": "busy", "If-Match": etag_of(repo, 1)},
    )
    assert response.status_code == 422 and response.json()["reasons"] == ["repository_busy"]


def test_action_event_and_outbox_metadata(client, signed_in, member_project, bind_repository, engine):
    project = member_project("event")
    repo = bind_repository(project)
    response = client.post(
        f"/api/v1/projects/{project}/repositories/{repo}/check-access",
        json={"revision": 1},
        headers=signed_in | {"Idempotency-Key": "event", "If-Match": etag_of(repo, 1)},
    )
    assert response.status_code == 202
    with engine.connect() as conn:
        recorded = conn.execute(select(event).where(event.c.project_id == project)).one()
        queued = conn.execute(select(outbox).where(outbox.c.project_id == project)).one()
    op_id = response.json()["status_url"].rsplit("/", 1)[1]
    assert recorded.type == "repository"
    assert recorded.payload == {
        "actor": "owner",
        "at": "2026-01-01T00:00:00+00:00",
        "action": "check-access",
        "repositoryId": repo,
        "operationId": op_id,
    }
    assert queued.topic == "repository.check_access"
    assert queued.payload == {"repositoryId": repo, "operationId": op_id, "epoch": 0}
