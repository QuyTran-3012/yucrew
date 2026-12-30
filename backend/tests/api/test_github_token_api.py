from uuid import uuid4

from sqlalchemy import select

from aegisflow.db.tables import audit_log, github_token_draft, idempotency_record
from aegisflow.runtime.sealed_box import WorkerBox


def test_create_draft_replay_and_secret_privacy(client, signed_in, member_project, engine, settings, caplog):
    project = member_project("github-draft-api")
    WorkerBox(engine, settings.data_dir)
    secret = "github_" + "pat_" + uuid4().hex
    path = f"/api/v1/projects/{project}/github-token-drafts"
    headers = signed_in | {"Idempotency-Key": uuid4().hex}
    body = {"profileRef": "default", "canRead": True, "canPush": True, "canOpenPr": True, "token": secret}
    first = client.post(path, json=body, headers=headers)
    assert first.status_code == 201
    assert not (settings.data_dir / "github").exists()
    second = client.post(path, json=body | {"token": "different-" + uuid4().hex}, headers=headers)
    assert second.json() == first.json()
    assert secret not in first.text + second.text + caplog.text
    with engine.connect() as conn:
        assert len(conn.execute(select(github_token_draft)).all()) == 1
        assert secret not in str(conn.execute(select(audit_log)).all())
        assert secret not in str(conn.execute(select(idempotency_record)).all())


def test_cancel_requires_revision_and_clears_secret(client, signed_in, member_project, engine, settings):
    from aegisflow.db.engine import etag_of

    project = member_project("github-cancel")
    WorkerBox(engine, settings.data_dir)
    path = f"/api/v1/projects/{project}/github-token-drafts"
    headers = signed_in | {"Idempotency-Key": uuid4().hex}
    body = {
        "profileRef": "default",
        "canRead": True,
        "canPush": True,
        "canOpenPr": True,
        "token": "github_" + "pat_" + uuid4().hex,
    }
    created = client.post(path, json=body, headers=headers).json()["value"]
    identity = created["id"]
    cancel_headers = signed_in | {"Idempotency-Key": uuid4().hex}
    url = f"{path}/{identity}/cancel"
    assert client.post(url, json={"revision": 1}, headers=cancel_headers).status_code == 428
    response = client.post(
        url, json={"revision": 1}, headers=cancel_headers | {"If-Match": etag_of(identity, 1)}
    )
    assert response.status_code == 200
    assert (
        client.post(
            url, json={"revision": 1}, headers=cancel_headers | {"If-Match": etag_of(identity, 1)}
        ).json()
        == response.json()
    )
    with engine.connect() as conn:
        row = (
            conn.execute(select(github_token_draft).where(github_token_draft.c.id == identity))
            .mappings()
            .one()
        )
        assert row["state"] == "cancelled" and row["ciphertext"] is None and row["key_id"] is None


def test_draft_denies_other_actors_and_does_not_echo_invalid_body(
    client, signed_in, member_project, app, owner, caplog
):
    from aegisflow.api.security import require_actor
    from aegisflow.api.sessions import Actor

    project = member_project("github-security")
    secret = "github_" + "pat_" + uuid4().hex
    path = f"/api/v1/projects/{project}/github-token-drafts"
    headers = signed_in | {"Idempotency-Key": uuid4().hex}
    body = {"profileRef": "default", "canRead": True, "canPush": True, "canOpenPr": True, "token": secret}
    invalid = client.post(path, json=body | {"canRead": secret}, headers=headers)
    assert invalid.status_code == 422
    assert secret not in invalid.text + caplog.text
    app.dependency_overrides[require_actor] = lambda: Actor(id=owner, kind="manager")
    denied = client.post(path, json=body, headers=headers)
    assert denied.status_code == 403
    assert secret not in denied.text + caplog.text
    app.dependency_overrides.clear()
    client.cookies.clear()
    assert client.post(path, json=body, headers=headers).status_code == 401


def test_draft_access_is_scoped_to_project(client, signed_in, member_project, make_project, engine, settings):
    from aegisflow.db.engine import etag_of

    project = member_project("github-owned")
    other = member_project("github-other")
    hidden = make_project("github-hidden")
    WorkerBox(engine, settings.data_dir)
    body = {
        "profileRef": "default",
        "canRead": True,
        "canPush": True,
        "canOpenPr": True,
        "token": "github_" + "pat_" + uuid4().hex,
    }
    headers = signed_in | {"Idempotency-Key": uuid4().hex}
    root = f"/api/v1/projects/{project}/github-token-drafts"
    item = client.post(root, json=body, headers=headers).json()["value"]
    cancel_headers = signed_in | {"Idempotency-Key": uuid4().hex, "If-Match": etag_of(item["id"], 1)}
    assert (
        client.post(
            f"/api/v1/projects/{other}/github-token-drafts/{item['id']}/cancel",
            json={"revision": 1},
            headers=cancel_headers,
        ).status_code
        == 404
    )
    assert (
        client.post(f"/api/v1/projects/{hidden}/github-token-drafts", json=body, headers=headers).status_code
        == 404
    )


def test_status_replace_remove_replay(client, signed_in, member_project, engine, settings):
    from aegisflow.delivery import github_token

    project = member_project("token-lifecycle-api")
    box = WorkerBox(engine, settings.data_dir)
    root = f"/api/v1/projects/{project}"
    headers = signed_in | {"Idempotency-Key": uuid4().hex}
    body = {
        "profileRef": "default",
        "canRead": True,
        "canPush": True,
        "canOpenPr": True,
        "repositoryUrl": "https://github.com/example/repo",
        "token": "github_" + "pat_" + uuid4().hex,
    }
    created = client.post(root + "/github-token-drafts", json=body, headers=headers).json()["value"]
    github_token.run_check(engine, settings.data_dir, box, created["id"], "worker", mode="simulated")
    status = client.get(root + "/github-token-status", params={"profileRef": "default"}).json()
    assert status["stored"] and status["storedAt"] and status["checkedAt"]
    assert status["result"] == "simulated" and status["simulated"]
    assert body["token"] not in str(status)
    stale = client.post(
        root + "/github-token-drafts", json=body, headers=signed_in | {"Idempotency-Key": uuid4().hex}
    )
    assert stale.status_code == 428
    remove_headers = signed_in | {"Idempotency-Key": uuid4().hex, "If-Match": status["etag"]}
    remove_body = {"profileRef": "default", "revision": status["revision"]}
    removed = client.post(root + "/github-token-remove", json=remove_body, headers=remove_headers)
    assert removed.status_code == 201
    assert (
        client.post(root + "/github-token-remove", json=remove_body, headers=remove_headers).json()
        == removed.json()
    )
    github_token.run_check(
        engine, settings.data_dir, box, removed.json()["value"]["id"], "worker", mode="simulated"
    )
    status = client.get(root + "/github-token-status", params={"profileRef": "default"}).json()
    assert status["stored"] is False and status["result"] == "removed"


def test_invalid_profile_is_a_safe_client_error(client, signed_in, member_project):
    project = member_project("invalid-token-profile")
    root = f"/api/v1/projects/{project}"
    headers = signed_in | {"Idempotency-Key": uuid4().hex}
    body = {
        "profileRef": "bad\x00profile",
        "canRead": True,
        "canPush": True,
        "canOpenPr": True,
        "token": "github_" + "pat_" + uuid4().hex,
    }
    assert client.post(root + "/github-token-drafts", json=body, headers=headers).status_code == 422
    assert (
        client.get(root + "/github-token-status", params={"profileRef": body["profileRef"]}).status_code
        == 422
    )


def test_status_does_not_echo_a_token_pasted_as_profile(client, signed_in, member_project):
    project = member_project("private-profile-query")
    secret = "github_" + "pat_" + uuid4().hex
    response = client.get(f"/api/v1/projects/{project}/github-token-status", params={"profileRef": secret})
    leaked = secret in response.text
    assert not leaked
    assert response.status_code == 422
