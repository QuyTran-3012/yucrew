from uuid import uuid4

import pytest
from sqlalchemy import select

from aegisflow.db.engine import etag_of
from aegisflow.db.tables import audit_log, github_token_draft, idempotency_record
from aegisflow.runtime.sealed_box import WorkerBox
from tests.secret_scan import database_rows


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


def test_bootstrap_token_api_worker_keeps_token_out_of_database_and_answers(
    client, signed_in, engine, settings, caplog
):
    from aegisflow.db import tables as t
    from aegisflow.delivery import github_token

    box = WorkerBox(engine, settings.data_dir)
    secret = "github_" + "pat_" + uuid4().hex
    headers = signed_in | {"Idempotency-Key": uuid4().hex}
    response = client.post(
        "/api/v1/bootstrap-token",
        json={"token": secret, "revision": 1},
        headers=headers | {"If-Match": etag_of("bootstrap-token", 1)},
    )
    assert response.status_code == 201
    assert secret not in response.text + caplog.text
    identity = response.json()["value"]["id"]
    ran = github_token.run_check(engine, settings.data_dir, box, identity, "worker", mode="simulated")
    with engine.connect() as conn:
        current = conn.execute(
            select(t.github_token_draft.c.state, t.github_token_draft.c.result_code).where(
                t.github_token_draft.c.id == identity
            )
        ).one()
    assert ran, current
    status = client.get("/api/v1/bootstrap-token")
    assert status.status_code == 200
    assert status.json()["stored"] is True
    assert status.json()["result"] == "simulated"
    assert secret not in status.text + caplog.text
    assert secret not in database_rows(engine)
    with engine.connect() as conn:
        draft = conn.execute(select(t.github_token_draft)).mappings().one()
        metadata = conn.execute(select(t.bootstrap_token)).mappings().one()
        assert draft["ciphertext"] is None and draft["key_id"] is None
        assert metadata["stored"] is True and secret not in str(metadata)
        assert secret not in str(conn.execute(select(t.audit_log)).all())


def test_bootstrap_token_remove_is_refused_while_enabled_then_removes_file(
    client, signed_in, engine, settings
):
    from sqlalchemy import insert

    from aegisflow.db import tables as t
    from aegisflow.delivery import github_token
    from aegisflow.delivery.credentials import read_token

    box = WorkerBox(engine, settings.data_dir)
    secret = "github_" + "pat_" + uuid4().hex
    created = client.post(
        "/api/v1/bootstrap-token",
        json={"token": secret, "revision": 1},
        headers=signed_in | {"Idempotency-Key": uuid4().hex, "If-Match": etag_of("bootstrap-token", 1)},
    )
    assert created.status_code == 201
    assert github_token.run_check(
        engine, settings.data_dir, box, created.json()["value"]["id"], "worker", mode="simulated"
    )
    status = client.get("/api/v1/bootstrap-token").json()
    with engine.begin() as conn:
        conn.execute(
            insert(t.safe_setting).values(key="bootstrap", value="on", revision=1, changed_by="owner")
        )
    headers = signed_in | {"Idempotency-Key": uuid4().hex, "If-Match": status["etag"]}
    remove_body = {"revision": status["revision"]}
    refused = client.post("/api/v1/bootstrap-token/remove", json=remove_body, headers=headers)
    assert refused.status_code == 422, refused.text
    assert "bootstrap_enabled" in refused.text
    assert read_token(settings.data_dir, "bootstrap") == secret
    assert secret not in database_rows(engine)
    with engine.begin() as conn:
        conn.execute(t.safe_setting.delete().where(t.safe_setting.c.key == "bootstrap"))
    # Bật bằng file cấu hình, không có hàng nào trong DB, thì vẫn là đang bật.
    installed = client.app.state.settings
    client.app.state.settings = installed.model_copy(update={"bootstrap": "on"})
    refused = client.post(
        "/api/v1/bootstrap-token/remove",
        json=remove_body,
        headers=signed_in | {"Idempotency-Key": uuid4().hex, "If-Match": status["etag"]},
    )
    client.app.state.settings = installed
    assert refused.status_code == 422 and "bootstrap_enabled" in refused.text
    removed = client.post(
        "/api/v1/bootstrap-token/remove",
        json=remove_body,
        headers=signed_in | {"Idempotency-Key": uuid4().hex, "If-Match": status["etag"]},
    )
    assert removed.status_code == 201
    assert github_token.run_check(
        engine, settings.data_dir, box, removed.json()["value"]["id"], "worker", mode="simulated"
    )
    assert not (settings.data_dir / "github/bootstrap/token").exists()
    assert secret not in client.get("/api/v1/bootstrap-token").text
    assert secret not in database_rows(engine)


def test_project_cannot_use_the_bootstrap_profile_name(engine, db, member_project):
    from aegisflow.delivery import github_token

    project = member_project("bootstrap-profile-reserved")
    with pytest.raises(github_token.DraftError):
        with engine.begin() as conn:
            github_token.create(conn, project, "bootstrap", "collision", "token-value", True, True, False)


def test_token_status_reads_github_mode_after_api_start(client, signed_in, member_project, engine):
    from sqlalchemy import insert

    from aegisflow.db import tables as t

    project = member_project("github-status-live-settings")
    with engine.begin() as conn:
        conn.execute(
            insert(t.safe_setting).values(key="github", value="real", revision=1, changed_by="owner")
        )
    response = client.get(f"/api/v1/projects/{project}/github-token-status", params={"profileRef": "default"})
    assert response.status_code == 200
    assert response.json()["simulated"] is False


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
