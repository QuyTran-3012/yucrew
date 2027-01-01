import inspect
import socket
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, insert, select, update

from aegisflow.api import repositories
from aegisflow.api.paging import decode_cursor, encode_cursor
from aegisflow.api.repository_rules import normalize_url
from aegisflow.db.tables import event, outbox, repository_binding, repository_operation, repository_profile


def test_cursor_round_trips_equal_sort_values_and_ids():
    at = datetime(2026, 1, 1, tzinfo=UTC)
    assert decode_cursor(encode_cursor(at, "a")) == (at.isoformat(), "a")
    assert decode_cursor(encode_cursor(at, "b")) == (at.isoformat(), "b")


@pytest.mark.parametrize("cursor", ["!", "e30", "WyJhIl0", ""])
def test_malformed_cursor_is_rejected(cursor):
    with pytest.raises(ValueError, match="invalid_cursor"):
        decode_cursor(cursor)


def test_repository_url_identity():
    assert {
        normalize_url(url)
        for url in (
            "https://github.com/Example/Repo.git",
            "git@github.com:example/repo",
            "ssh://git@github.com/example/repo",
        )
    } == {"https://github.com/example/repo"}


def test_registration_starts_one_operation(client, signed_in, member_project, engine):
    project = member_project("test")
    with engine.begin() as conn:
        conn.execute(insert(repository_profile).values(project_id=project, ref="profile", can_read=True))
    path = f"/api/v1/projects/{project}/repositories"
    body = {"url": "https://github.com/example/repo", "profileRef": "profile"}
    headers = signed_in | {"Idempotency-Key": "one"}
    first = client.post(path, json=body, headers=headers)
    assert first.status_code == 201
    assert client.post(path, json=body, headers=headers).json() == first.json()
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(repository_operation)) == 1


def test_repository_branch_can_be_updated_with_revision_and_idempotency(
    client, signed_in, member_project, engine
):
    project = member_project("branch-update")
    with engine.begin() as conn:
        conn.execute(
            insert(repository_profile).values(
                project_id=project,
                ref="profile",
                can_read=True,
                can_push=True,
                can_open_pr=True,
            )
        )
    base = f"/api/v1/projects/{project}"
    headers = signed_in | {"Idempotency-Key": "register"}
    created = client.post(
        base + "/repositories",
        json={"url": "https://github.com/example/repo", "profileRef": "profile"},
        headers=headers,
    )
    repository_id = created.json()["value"]["repositoryId"]
    with engine.begin() as conn:
        conn.execute(
            update(repository_operation)
            .where(
                repository_operation.c.project_id == project,
                repository_operation.c.repository_id == repository_id,
            )
            .values(status="succeeded", finished_at=func.clock_timestamp())
        )
    current = client.get(base + "/repositories/" + repository_id).json()
    update_headers = signed_in | {
        "Idempotency-Key": "branch-update",
        "If-Match": current["etag"],
    }
    changed = client.post(
        base + f"/repositories/{repository_id}/profile",
        json={"revision": current["data"]["revision"], "defaultBranch": "release"},
        headers=update_headers,
    )
    assert changed.status_code == 200
    assert changed.json()["kind"] == "recorded"
    assert client.get(base + "/repositories/" + repository_id).json()["data"]["default_branch"] == "release"
    assert (
        client.post(
            base + f"/repositories/{repository_id}/profile",
            json={"revision": current["data"]["revision"], "defaultBranch": "release"},
            headers=update_headers,
        ).json()
        == changed.json()
    )


def test_branch_only_update_preserves_checked_permissions(client, signed_in, member_project, engine):
    project = member_project("branch-keeps-permissions")
    with engine.begin() as conn:
        conn.execute(
            insert(repository_profile).values(
                project_id=project, ref="profile", can_read=True, can_push=True, can_open_pr=True
            )
        )
    base = f"/api/v1/projects/{project}"
    created = client.post(
        base + "/repositories",
        json={"url": "https://github.com/example/repo", "profileRef": "profile"},
        headers=signed_in | {"Idempotency-Key": "register-checked"},
    )
    repository_id = created.json()["value"]["repositoryId"]
    with engine.begin() as conn:
        conn.execute(
            update(repository_binding)
            .where(repository_binding.c.project_id == project, repository_binding.c.id == repository_id)
            .values(
                permissions={"can_read": True, "can_push": True, "can_open_pr": True},
                checked_at=func.clock_timestamp(),
                check_source="worker",
                permission_revision=7,
            )
        )
        conn.execute(
            update(repository_operation)
            .where(
                repository_operation.c.project_id == project,
                repository_operation.c.repository_id == repository_id,
            )
            .values(status="succeeded", finished_at=func.clock_timestamp())
        )
    current = client.get(base + "/repositories/" + repository_id).json()
    changed = client.post(
        base + f"/repositories/{repository_id}/profile",
        json={"revision": current["data"]["revision"], "defaultBranch": "release"},
        headers=signed_in | {"Idempotency-Key": "branch-only", "If-Match": current["etag"]},
    )
    assert changed.status_code == 200
    after = client.get(base + "/repositories/" + repository_id).json()["data"]
    assert after["permissions"] == {"can_read": True, "can_push": True, "can_open_pr": True}
    assert after["checked_at"] == current["data"]["checked_at"]
    assert after["permission_revision"] == 7


def test_invalid_repository_branch_is_refused(client, signed_in, member_project, engine):
    project = member_project("invalid-branch-update")
    with engine.begin() as conn:
        conn.execute(insert(repository_profile).values(project_id=project, ref="profile", can_read=True))
    base = f"/api/v1/projects/{project}"
    created = client.post(
        base + "/repositories",
        json={"url": "https://github.com/example/repo", "profileRef": "profile"},
        headers=signed_in | {"Idempotency-Key": "register"},
    )
    repository_id = created.json()["value"]["repositoryId"]
    with engine.begin() as conn:
        conn.execute(
            update(repository_operation)
            .where(
                repository_operation.c.project_id == project,
                repository_operation.c.repository_id == repository_id,
            )
            .values(status="succeeded", finished_at=func.clock_timestamp())
        )
    current = client.get(base + "/repositories/" + repository_id).json()
    response = client.post(
        base + f"/repositories/{repository_id}/profile",
        json={"revision": current["data"]["revision"], "defaultBranch": "../unsafe"},
        headers=signed_in | {"Idempotency-Key": "invalid-branch", "If-Match": current["etag"]},
    )
    assert response.status_code == 422
    assert response.json()["reasons"] == ["invalid_branch"]


@pytest.mark.parametrize(
    "url",
    [
        "https://user@github.com/a/b",
        "https://github.com/a/b?q=1",
        "https://github.com/a/b#x",
        "https://example.com/a/b",
        "https://github.com/a/b/c",
        "file:/a/b",
        "ext::x",
        "https://github.com/a/%2fb",
        "https://github.com/a/\\b",
        "https://github.com/a/ b",
        "https://github.com/a/b..c",
        "x" * 513,
    ],
)
def test_unsafe_url_is_refused_without_echo(url, client, signed_in, member_project, caplog):
    project = member_project("test")
    response = client.post(
        f"/api/v1/projects/{project}/repositories",
        json={"url": url, "profileRef": "p"},
        headers=signed_in | {"Idempotency-Key": "key"},
    )
    assert response.status_code == 422
    assert response.json()["reasons"] == ["invalid_repository_url"]
    assert url not in response.text and url not in caplog.text


def test_ui_cannot_set_clone_path_or_credentials(client, signed_in, member_project):
    project = member_project("test")
    for field in ("clonePath", "credentials"):
        response = client.post(
            f"/api/v1/projects/{project}/repositories",
            json={"url": "https://github.com/a/b", "profileRef": "p", field: "value"},
            headers=signed_in | {"Idempotency-Key": "key"},
        )
        assert response.status_code == 422


def test_other_project_sees_404_for_binding_operation_and_event(
    client, signed_in, member_project, bind_repository
):
    first, second = member_project("first"), member_project("second")
    repo = bind_repository(first)
    for suffix in (
        f"repositories/{repo}",
        f"repositories/{repo}/operations",
        f"repository-operations/{repo}",
    ):
        assert client.get(f"/api/v1/projects/{second}/{suffix}").status_code == 404


def test_no_subprocess_or_socket_is_used_by_the_routes(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("unexpected process or socket")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    source = inspect.getsource(repositories)
    assert "subprocess" not in source and "socket" not in source


def test_two_posts_with_one_key_create_one_operation(client, signed_in, member_project, engine):
    test_registration_starts_one_operation(client, signed_in, member_project, engine)


def test_ssh_and_https_urls_of_one_repo_conflict(client, signed_in, member_project, engine):
    first, second = member_project("one"), member_project("two")
    with engine.begin() as conn:
        conn.execute(
            insert(repository_profile),
            [{"project_id": p, "ref": "p", "can_read": True} for p in (first, second)],
        )
    headers = signed_in | {"Idempotency-Key": "key"}
    a = client.post(
        f"/api/v1/projects/{first}/repositories",
        json={"url": "https://github.com/a/b", "profileRef": "p"},
        headers=headers,
    )
    b = client.post(
        f"/api/v1/projects/{second}/repositories",
        json={"url": "git@github.com:a/b.git", "profileRef": "p"},
        headers=headers,
    )
    assert a.status_code == 201
    assert b.status_code == 409 and b.json()["code"] == "repository_already_bound"
    assert b.json()["value"] == {"projectId": first, "projectName": "one"}


def test_already_bound_project_details_require_project_read_access(client, signed_in, member_project, engine):
    first, second = member_project("visible-target"), member_project("hidden-target")
    with engine.begin() as conn:
        conn.execute(
            insert(repository_profile),
            [{"project_id": project, "ref": "p", "can_read": True} for project in (first, second)],
        )
    headers = signed_in | {"Idempotency-Key": "bound-visible"}
    created = client.post(
        f"/api/v1/projects/{first}/repositories",
        json={"url": "https://github.com/a/b", "profileRef": "p"},
        headers=headers,
    )
    assert created.status_code == 201
    with engine.begin() as conn:
        from aegisflow.db.tables import project_member

        conn.execute(project_member.delete().where(project_member.c.project_id == first))
    hidden = client.post(
        f"/api/v1/projects/{second}/repositories",
        json={"url": "https://github.com/a/b", "profileRef": "p"},
        headers=signed_in | {"Idempotency-Key": "bound-hidden"},
    )
    assert hidden.status_code == 409
    assert hidden.json()["code"] == "repository_already_bound"
    assert "value" not in hidden.json()


def test_concurrent_registration_one_winner(client, signed_in, member_project, engine):

    projects = (member_project("one"), member_project("two"))
    with engine.begin() as conn:
        conn.execute(
            insert(repository_profile), [{"project_id": p, "ref": "p", "can_read": True} for p in projects]
        )

    def register(project):
        return client.post(
            f"/api/v1/projects/{project}/repositories",
            json={"url": "https://github.com/a/b", "profileRef": "p"},
            headers=signed_in | {"Idempotency-Key": "key"},
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(register, projects))
    assert sorted(statuses) == [201, 409]


def test_check_access_and_reads(client, signed_in, member_project, engine):
    project = member_project("test")
    with engine.begin() as conn:
        conn.execute(insert(repository_profile).values(project_id=project, ref="p", can_read=True))
    base = f"/api/v1/projects/{project}"
    body = {"url": "git@github.com:a/b.git", "profileRef": "p"}
    headers = signed_in | {"Idempotency-Key": "check"}
    checked = client.post(base + "/repositories/check", json=body, headers=headers)
    assert checked.status_code == 200
    assert checked.json()["value"]["url"] == "https://github.com/a/b"
    with engine.connect() as conn:
        for table in (repository_binding, repository_operation, event, outbox):
            assert conn.scalar(select(func.count()).select_from(table)) == 0
    assert client.get(base + "/repository-profiles").json() == ["p"]
    created = client.post(
        base + "/repositories", json=body, headers=signed_in | {"Idempotency-Key": "create"}
    )
    ids = created.json()["value"]
    repo = client.get(base + "/repositories/" + ids["repositoryId"]).json()
    assert repo["data"]["status"] == "checking" and repo["clonePath"] is None
    assert len(client.get(base + "/repositories").json()["items"]) == 1
    assert len(client.get(base + "/repositories/" + ids["repositoryId"] + "/operations").json()["items"]) == 1
    assert (
        client.get(base + "/repository-operations/" + ids["operationId"]).json()["data"]["status"]
        == "running"
    )


def test_nul_profile_is_unavailable(client, signed_in, member_project):
    project = member_project("nul")
    response = client.post(
        f"/api/v1/projects/{project}/repositories",
        json={"url": "https://github.com/a/b", "profileRef": "p\x00x"},
        headers=signed_in | {"Idempotency-Key": "nul"},
    )
    assert response.status_code == 422
    assert response.json()["reasons"] == ["profile_unavailable"]


@pytest.mark.parametrize("resource", ["repositories", "repository-operations"])
def test_nul_id_is_not_found(client, signed_in, member_project, resource):
    project = member_project("nul-id")
    assert client.get(f"/api/v1/projects/{project}/{resource}/bad%00id").status_code == 404
