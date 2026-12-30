import pytest

from tests.api.conftest import *  # noqa: F403


def test_installed_library_metadata(client, signed_in):
    response = client.get("/api/v1/library/installed")
    assert response.status_code == 200
    data = response.json()
    assert len(data["digest"]) == 64
    assert data["counts"]
    assert isinstance(data["unproven"], list)
    assert data["imported"] is False


def test_installed_library_read_error_is_closed(client, signed_in, monkeypatch, tmp_path, app):
    monkeypatch.setattr(app.state, "evals_root", tmp_path)
    response = client.get("/api/v1/library/installed")
    assert response.status_code == 503
    assert response.json()["code"] == "read_error"
    assert str(tmp_path) not in response.text


def test_import_replay_and_approve(client, signed_in, app, tmp_path, engine):
    from tests.k22.library_support import small_library

    small_library(tmp_path / "library", (("a" * 64, None),))
    app.state.evals_root = tmp_path
    digest = client.get("/api/v1/library/installed").json()["digest"]
    headers = signed_in | {"Idempotency-Key": "import-one"}
    first = client.post("/api/v1/library/import", headers=headers, json={"digest": digest})
    assert first.status_code == 200
    assert (
        client.post("/api/v1/library/import", headers=headers, json={"digest": digest}).json() == first.json()
    )
    assert (
        client.post("/api/v1/library/import", headers=headers, json={"digest": "0" * 64}).status_code == 409
    )
    release = first.json()["value"]
    response = client.post(
        f"/api/v1/library/releases/{digest}/approve",
        headers=signed_in
        | {
            "Idempotency-Key": "approve",
            "If-Match": client.get(f"/api/v1/library/releases/{digest}").headers["etag"],
        },
        json={"revision": release["revision"]},
    )
    assert response.status_code == 200
    assert response.json()["value"]["state"] == "approved"


def test_revoke_replay_upgrade_and_audit(client, signed_in, app, tmp_path, engine):
    from sqlalchemy import select

    from aegisflow.db import tables as t
    from tests.k22.library_support import small_library

    source = "a" * 64
    small_library(tmp_path / "library", ((source, None),))
    app.state.evals_root = tmp_path
    digest = client.get("/api/v1/library/installed").json()["digest"]
    headers = signed_in | {"Idempotency-Key": "import"}
    assert client.post("/api/v1/library/import", headers=headers, json={"digest": digest}).status_code == 200
    body = {"sourceDigest": source, "reason": "outdated", "revision": None}
    headers = signed_in | {"Idempotency-Key": "revoke"}
    first = client.post("/api/v1/library/revoke", headers=headers, json=body)
    assert first.status_code == 200
    assert first.json()["value"]["revision"] == 1
    body2 = body | {"reason": "rights", "revision": 1}
    second = client.post(
        "/api/v1/library/revoke", headers=signed_in | {"Idempotency-Key": "upgrade"}, json=body2
    )
    assert second.status_code == 200
    assert second.json()["value"]["revision"] == 2
    assert client.post("/api/v1/library/revoke", headers=headers, json=body).json() == first.json()
    assert (
        client.post("/api/v1/library/revoke", headers=headers, json=body2).json()["code"]
        == "idempotency_conflict"
    )
    with engine.connect() as conn:
        audits = (
            conn.execute(select(t.audit_log.c.detail).where(t.audit_log.c.action == "library.revoke"))
            .scalars()
            .all()
        )
    assert [entry["reason"] for entry in audits] == ["outdated", "rights"]


def test_binding_two_tabs_preserves_request(
    client, signed_in, app, engine, owner, member_project, seed_gate, settings
):
    from pathlib import Path

    from aegisflow.context import agent_versions
    from aegisflow.contracts.library import LibraryPolicy
    from aegisflow.library import bindings, loader
    from tests.k22.test_c15 import serve  # noqa: F401

    root = Path(__file__).resolve().parents[3]
    bundle = agent_versions.installed_bundle(root, settings)
    release = loader.read_library(root / "library")
    bundle = agent_versions.with_library(
        bundle, release.files, LibraryPolicy(library_digest=release.digest, stages=())
    )
    from aegisflow.library import lifecycle

    candidate = lifecycle.prepare(root / "library")
    with engine.begin() as conn:
        agent_versions.save(conn, bundle, "installed", bundle.version)
        lifecycle.import_release(conn, candidate, owner)
    app.state.agent_bundle = bundle
    project = member_project("binding")
    gate = seed_gate(project)
    url = f"/api/v1/projects/{project}/library"
    tag = client.get(url).headers["etag"]
    first = client.post(
        url,
        headers=signed_in | {"Idempotency-Key": "one", "If-Match": tag},
        json={"revision": 0, "scopes": []},
    )
    assert first.status_code == 200
    second = client.post(
        url,
        headers=signed_in | {"Idempotency-Key": "two", "If-Match": tag},
        json={"revision": 0, "scopes": []},
    )
    assert second.status_code == 412
    with engine.connect() as conn:
        assert bindings.pinned(conn, project, gate.request_id) is None
        current = bindings.current(conn, project)
        assert current is not None and current.revision == 1
    tag = client.get(url).headers["etag"]
    body = {
        "revision": 1,
        "scopes": [{"path": path, "stack_id": "typescript", "versions": {}} for path in (".", "apps/web")],
    }
    headers = signed_in | {"Idempotency-Key": "scope", "If-Match": tag}
    saved = client.post(url, headers=headers, json=body)
    assert saved.status_code == 200
    tag = client.get(url).headers["etag"]
    for key, scope, code in (
        ("unknown", {"path": "src", "stack_id": "not-a-stack", "versions": {}}, "unknown_stack"),
        (
            "version",
            {"path": "src", "stack_id": "typescript", "versions": {"typescript": "1.0"}},
            "unsupported_version",
        ),
    ):
        result = client.post(
            url,
            headers=signed_in | {"Idempotency-Key": key, "If-Match": tag},
            json={"revision": 2, "scopes": [scope]},
        )
        assert result.status_code == 422 and result.json()["code"] == code
        assert result.json()["folder"] == scope["path"]
    escaped = client.post(
        url,
        headers=signed_in | {"Idempotency-Key": "escape", "If-Match": tag},
        json={"revision": 2, "scopes": [{"path": "../other", "stack_id": "typescript", "versions": {}}]},
    )
    assert escaped.status_code == 422
    assert client.post(url, headers=headers, json=body).json() == saved.json()


def test_changed_installed_file_rejects_import(client, signed_in, app, tmp_path):
    from tests.k22.library_support import small_library

    root = small_library(tmp_path / "library", (("a" * 64, None),))
    app.state.evals_root = tmp_path
    digest = client.get("/api/v1/library/installed").json()["digest"]
    path = root / "foundation" / "rules.md"
    path.write_text(path.read_text() + "\n")
    result = client.post(
        "/api/v1/library/import", headers=signed_in | {"Idempotency-Key": "changed"}, json={"digest": digest}
    )
    assert result.status_code == 409
    assert result.json()["code"] == "library_changed"


def test_security_matrix(client, signed_in, app, engine, member_project):
    import uuid

    from sqlalchemy import insert

    from aegisflow.api.security import require_actor
    from aegisflow.api.sessions import Actor
    from aegisflow.db import tables as t

    project = member_project("matrix")
    stranger_project = member_project("stranger")
    actor_id = uuid.uuid4().hex
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id=actor_id, kind="manager", name="member"))
        conn.execute(insert(t.project_member).values(project_id=project, actor_id=actor_id))
    endpoints = [
        ("/api/v1/library/import", {"digest": "a" * 64}),
        ("/api/v1/library/releases/" + "a" * 64 + "/approve", {"revision": 1}),
        ("/api/v1/library/revoke", {"sourceDigest": "a" * 64, "reason": "rights", "revision": None}),
        (f"/api/v1/projects/{project}/library", {"revision": 0, "scopes": []}),
    ]
    for path, body in endpoints:
        assert (
            client.post(
                path, json=body, headers={"Origin": signed_in["Origin"], "Idempotency-Key": "csrf"}
            ).status_code
            == 403
        )
    app.dependency_overrides[require_actor] = lambda: Actor(id=actor_id, kind="manager")
    try:
        assert client.get("/api/v1/library/installed").status_code == 404
        for path, body in endpoints:
            assert (
                client.post(path, json=body, headers=signed_in | {"Idempotency-Key": "member"}).status_code
                == 404
            )
        assert (
            client.post(
                f"/api/v1/projects/{stranger_project}/library",
                json={"revision": 0, "scopes": []},
                headers=signed_in | {"Idempotency-Key": "stranger"},
            ).status_code
            == 404
        )
    finally:
        app.dependency_overrides.clear()
    client.cookies.clear()
    assert client.get("/api/v1/library/installed").status_code == 401
    for path, body in endpoints:
        assert client.post(
            path, json=body, headers={"Origin": signed_in["Origin"], "Idempotency-Key": "unsigned"}
        ).status_code in (401, 403)


def test_concurrent_approval_and_revocation(client, signed_in, app, tmp_path, engine):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from tests.k22.library_support import small_library

    source = "a" * 64
    small_library(tmp_path / "library", ((source, None),))
    app.state.evals_root = tmp_path
    digest = client.get("/api/v1/library/installed").json()["digest"]
    assert (
        client.post(
            "/api/v1/library/import",
            headers=signed_in | {"Idempotency-Key": "import-race"},
            json={"digest": digest},
        ).status_code
        == 200
    )
    tag = client.get(f"/api/v1/library/releases/{digest}").headers["etag"]
    barrier = Barrier(2, timeout=10)

    def approve():
        barrier.wait()
        return client.post(
            f"/api/v1/library/releases/{digest}/approve",
            headers=signed_in | {"Idempotency-Key": "approve-race", "If-Match": tag},
            json={"revision": 1},
        )

    def revoke():
        barrier.wait()
        return client.post(
            "/api/v1/library/revoke",
            headers=signed_in | {"Idempotency-Key": "revoke-race"},
            json={"sourceDigest": source, "reason": "rights", "revision": None},
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.submit(approve), pool.submit(revoke)
        approval, revocation = a.result(timeout=30), b.result(timeout=30)
    assert revocation.status_code == 200
    assert approval.status_code in (200, 409, 412)
    if approval.status_code == 409:
        assert approval.json()["code"] == "library_revoked"
    detail = client.get(f"/api/v1/library/releases/{digest}").json()
    assert any(item["state"] == "revoked_rights" for item in detail["items"])


def test_concurrent_import_and_revocation(client, signed_in, app, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from tests.k22.library_support import small_library

    source = "a" * 64
    root = small_library(tmp_path / "library", ((source, None),))
    app.state.evals_root = tmp_path
    old = client.get("/api/v1/library/installed").json()["digest"]
    assert (
        client.post(
            "/api/v1/library/import", headers=signed_in | {"Idempotency-Key": "first"}, json={"digest": old}
        ).status_code
        == 200
    )
    path = root / "foundation" / "rules.md"
    path.write_text(path.read_text() + "\n")
    new = client.get("/api/v1/library/installed").json()["digest"]
    barrier = Barrier(2, timeout=10)

    def do_import():
        barrier.wait()
        return client.post(
            "/api/v1/library/import",
            headers=signed_in | {"Idempotency-Key": "race-import"},
            json={"digest": new},
        )

    def do_revoke():
        barrier.wait()
        return client.post(
            "/api/v1/library/revoke",
            headers=signed_in | {"Idempotency-Key": "race-revoke"},
            json={"sourceDigest": source, "reason": "rights", "revision": None},
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.submit(do_import), pool.submit(do_revoke)
        imported, revoked = a.result(timeout=30), b.result(timeout=30)
    assert imported.status_code == revoked.status_code == 200
    for digest in (old, new):
        detail = client.get(f"/api/v1/library/releases/{digest}").json()
        assert any(item["state"] == "revoked_rights" for item in detail["items"])


def test_decision_codes_and_source_view(client, signed_in, app, tmp_path, engine):
    from sqlalchemy import update

    from aegisflow.db import tables as t
    from tests.k22.library_support import small_library

    source = "a" * 64
    small_library(tmp_path / "library", ((source, None),))
    app.state.evals_root = tmp_path
    digest = client.get("/api/v1/library/installed").json()["digest"]
    assert (
        client.post(
            "/api/v1/library/import",
            headers=signed_in | {"Idempotency-Key": "import"},
            json={"digest": digest},
        ).status_code
        == 200
    )
    url = f"/api/v1/library/releases/{digest}/approve"
    detail_url = f"/api/v1/library/releases/{digest}"
    with engine.begin() as conn:
        conn.execute(
            update(t.library_release).where(t.library_release.c.digest == digest).values(state="draft")
        )
    tag = client.get(detail_url).headers["etag"]
    from aegisflow.db.engine import etag_of

    forged = client.post(
        url,
        headers=signed_in | {"Idempotency-Key": "forged", "If-Match": etag_of("library:" + digest, 1)},
        json={"revision": 1},
    )
    assert forged.status_code == 412
    response = client.post(
        url, headers=signed_in | {"Idempotency-Key": "no-proof", "If-Match": tag}, json={"revision": 1}
    )
    assert response.status_code == 409 and response.json()["code"] == "not_verified"
    unproven = {i["id"] for i in client.get(detail_url).json()["items"] if i["state"] == "unproven"}
    assert unproven and set(response.json()["ids"]) == unproven
    response = client.post(url, headers=signed_in | {"Idempotency-Key": "missing-etag"}, json={"revision": 1})
    assert response.status_code == 428
    response = client.post(
        url, headers=signed_in | {"Idempotency-Key": "old", "If-Match": tag}, json={"revision": 2}
    )
    assert response.status_code == 412
    body = {"sourceDigest": source, "reason": "outdated", "revision": None}
    assert (
        client.post(
            "/api/v1/library/revoke", headers=signed_in | {"Idempotency-Key": "outdated"}, json=body
        ).status_code
        == 200
    )
    detail = client.get(detail_url)
    sources = [
        src for item in detail.json()["items"] for src in (item["sources"] or []) if src["digest"] == source
    ]
    assert sources and all(
        src["revokedReason"] == "outdated" and src["revokedRevision"] == 1 for src in sources
    )
    response = client.post(
        url,
        headers=signed_in | {"Idempotency-Key": "revoked-approve", "If-Match": detail.headers["etag"]},
        json={"revision": 1},
    )
    assert response.status_code == 409 and response.json()["code"] == "library_revoked"
    response = client.post(
        "/api/v1/library/revoke", headers=signed_in | {"Idempotency-Key": "stale"}, json=body
    )
    assert (
        response.status_code == 409
        and response.json()["code"] == "stale"
        and response.json()["revision"] == 1
    )
    response = client.post(
        "/api/v1/library/revoke",
        headers=signed_in | {"Idempotency-Key": "repeat"},
        json=body | {"revision": 1},
    )
    assert response.status_code == 409 and response.json()["code"] == "revoked"
    response = client.post(
        "/api/v1/library/revoke",
        headers=signed_in | {"Idempotency-Key": "missing"},
        json=body | {"sourceDigest": "b" * 64},
    )
    assert response.status_code == 404


def test_binding_without_active_library(client, signed_in, member_project):
    project = member_project("no library")
    url = f"/api/v1/projects/{project}/library"
    response = client.post(
        url,
        headers=signed_in | {"Idempotency-Key": "none", "If-Match": client.get(url).headers["etag"]},
        json={"revision": 0, "scopes": []},
    )
    assert response.status_code == 409 and response.json()["code"] == "library_missing"


@pytest.mark.parametrize("approve_first", [True, False])
def test_approval_and_revocation_in_both_orders(client, signed_in, app, tmp_path, approve_first):
    from tests.k22.library_support import small_library

    source = "a" * 64
    small_library(tmp_path / "library", ((source, None),))
    app.state.evals_root = tmp_path
    digest = client.get("/api/v1/library/installed").json()["digest"]
    assert (
        client.post(
            "/api/v1/library/import",
            headers=signed_in | {"Idempotency-Key": "import"},
            json={"digest": digest},
        ).status_code
        == 200
    )

    def approve():
        tag = client.get(f"/api/v1/library/releases/{digest}").headers["etag"]
        return client.post(
            f"/api/v1/library/releases/{digest}/approve",
            headers=signed_in | {"Idempotency-Key": "approve", "If-Match": tag},
            json={"revision": 1},
        )

    def revoke():
        return client.post(
            "/api/v1/library/revoke",
            headers=signed_in | {"Idempotency-Key": "revoke"},
            json={"sourceDigest": source, "reason": "rights", "revision": None},
        )

    if approve_first:
        assert approve().status_code == 200
        assert revoke().status_code == 200
    else:
        assert revoke().status_code == 200
        result = approve()
        assert result.status_code == 409 and result.json()["code"] == "library_revoked"


@pytest.mark.parametrize("import_first", [True, False])
def test_import_and_revocation_in_both_orders(client, signed_in, app, tmp_path, import_first):
    from tests.k22.library_support import small_library

    source = "a" * 64
    root = small_library(tmp_path / "library", ((source, None),))
    app.state.evals_root = tmp_path
    old = client.get("/api/v1/library/installed").json()["digest"]
    assert (
        client.post(
            "/api/v1/library/import", headers=signed_in | {"Idempotency-Key": "first"}, json={"digest": old}
        ).status_code
        == 200
    )
    path = root / "foundation" / "rules.md"
    path.write_text(path.read_text() + "\n")
    new = client.get("/api/v1/library/installed").json()["digest"]

    def do_import():
        return client.post(
            "/api/v1/library/import", headers=signed_in | {"Idempotency-Key": "second"}, json={"digest": new}
        )

    def revoke():
        return client.post(
            "/api/v1/library/revoke",
            headers=signed_in | {"Idempotency-Key": "revoke"},
            json={"sourceDigest": source, "reason": "rights", "revision": None},
        )

    first, second = (do_import, revoke) if import_first else (revoke, do_import)
    assert first().status_code == second().status_code == 200
    for digest in (old, new):
        assert any(
            item["state"] == "revoked_rights"
            for item in client.get(f"/api/v1/library/releases/{digest}").json()["items"]
        )


def test_the_published_answer_of_each_command_is_the_real_one():
    """Client web sinh kiểu từ đây; thiếu khai báo thì phía web phải đoán."""
    import json
    from pathlib import Path

    paths = json.loads((Path(__file__).resolve().parents[3] / "contracts/openapi.json").read_text())["paths"]
    expected = {
        "/api/v1/library/import": "ReleaseRecorded",
        "/api/v1/library/releases/{digest}/approve": "ReleaseRecorded",
        "/api/v1/library/revoke": "RevocationRecorded",
        "/api/v1/projects/{project_id}/library": "BindingRecorded",
    }
    for path, name in expected.items():
        schema = paths[path]["post"]["responses"]["200"]["content"]["application/json"]["schema"]
        assert schema == {"$ref": f"#/components/schemas/{name}"}
