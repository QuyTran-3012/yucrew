"""HTTP đăng nhập: revision, bí mật và PTY giả qua DB thật."""

from uuid import uuid4

import pytest
from sqlalchemy import select

from aegisflow.db import tables as t
from aegisflow.runtime.sealed_box import WorkerBox
from tests.api.test_accounts import post

BASE = "/api/v1/accounts/signin"


@pytest.mark.parametrize("cli,method", [("codex", "browser"), ("claude", "browser"), ("claude", "paste")])
def test_start_method_and_replay(engine, client, signed_in, settings, cli, method):
    WorkerBox(engine, settings.data_dir)
    headers = signed_in | {"Idempotency-Key": uuid4().hex}
    body = {"cli": cli, "label": "Test", "method": method}
    response = client.post(BASE, headers=headers, json=body)
    assert response.status_code == 201
    assert response.json()["value"]["method"] == method
    assert client.post(BASE, headers=headers, json=body | {"method": "device"}).status_code == 409


def test_invalid_and_disabled_method(engine, client, signed_in, settings, monkeypatch):
    WorkerBox(engine, settings.data_dir)
    bad = post(client, signed_in, BASE, {"cli": "codex", "label": "Test", "method": "paste"})
    assert bad.status_code == 422
    monkeypatch.setenv("YUCREW_CLAUDE_PASTE", "off")
    off = post(client, signed_in, BASE, {"cli": "claude", "label": "Test", "method": "paste"})
    assert off.status_code == 422 and off.json()["reasons"] == ["method_off"]
    assert client.get("/api/v1/accounts").json()["claudePasteEnabled"] is False


def test_browser_refuses_submitted_code(engine, client, signed_in, settings):
    WorkerBox(engine, settings.data_dir)
    item = start(client, signed_in, method="browser")
    with engine.begin() as conn:
        conn.execute(
            t.runtime_signin_session.update().values(
                revision=2,
                state="waiting",
                result_code="paste_code",
                checked_link="https://claude.com/cai/oauth/authorize?redirect_uri=http%3A%2F%2Flocalhost%3A1234%2Fcallback",
            )
        )
    item = client.get(BASE + "/" + item["id"]).json()
    assert item["codeRequested"] is False
    response = post(
        client,
        signed_in,
        BASE + "/" + item["id"] + "/code",
        {"revision": item["revision"], "code": "fake"},
        **{"If-Match": item["etag"]},
    )
    assert response.status_code == 409 and response.json()["code"] == "code_not_requested"


def start(client, headers, cli="claude", **over):
    over.setdefault("method", "paste" if cli == "claude" else "device")
    response = post(client, headers, BASE, dict(cli=cli, label="Test") | over)
    assert response.status_code == 201
    return response.json()["value"]


def test_start_replay_and_current(engine, client, signed_in, settings):
    WorkerBox(engine, settings.data_dir)
    headers = signed_in | {"Idempotency-Key": uuid4().hex}
    body = dict(cli="claude", label="Test")
    response = client.post(BASE, headers=headers, json=body)
    assert response.status_code == 201
    item = response.json()["value"]
    assert item["method"] == "browser"
    import hashlib

    from aegisflow.contracts.base import canonical_json
    from aegisflow.runtime import account_signin as service

    with engine.begin() as conn:
        row = conn.execute(select(t.runtime_signin_session)).mappings().one()
        assert (
            item["id"]
            == hashlib.sha256(
                canonical_json([row["owner_id"], "signin", headers["Idempotency-Key"]])
            ).hexdigest()
        )
        assert (
            service.create_session(conn, row["owner_id"], "claude", "Test", identity=item["id"])["id"]
            == item["id"]
        )
    assert client.post(BASE, headers=headers, json=body).json() == response.json()
    for changed in ({"label": "Changed"}, {"label": "Test\n"}, {"cli": "codex"}, {"accountId": uuid4().hex}):
        assert client.post(BASE, headers=headers, json=body | changed).status_code == 409
    assert client.get(BASE + "/current").json() == item
    assert client.get(BASE + "/" + item["id"]).json() == item
    with engine.connect() as conn:
        assert len(conn.execute(select(t.runtime_signin_session)).all()) == 1


def test_preconditions_errors_expired_view_and_box(engine, client, signed_in, settings, owner):
    from datetime import timedelta

    from sqlalchemy import func, update

    response = post(client, signed_in, BASE, dict(cli="claude", label="Test"))
    assert response.status_code == 503 and response.json()["code"] == "box_unavailable"
    with engine.connect() as conn:
        assert not conn.scalar(select(t.runtime_signin_session.c.id))
    WorkerBox(engine, settings.data_dir)
    assert (
        post(client, signed_in, BASE, dict(cli="claude", label="Test", accountId=uuid4().hex)).status_code
        == 404
    )
    for fields, reason in ((dict(cli="bad"), "cli_invalid"), (dict(label=" "), "form_invalid")):
        response = post(client, signed_in, BASE, dict(cli="claude", label="Test") | fields)
        assert response.status_code == 422 and response.json()["reasons"] == [reason]
    item = start(client, signed_in)
    path = BASE + "/" + item["id"]
    for action in ("code", "cancel"):
        body = dict(revision=item["revision"]) | ({"code": "made-up"} if action == "code" else {})
        assert post(client, signed_in, path + "/" + action, body).status_code == 428
        stale = post(client, signed_in, path + "/" + action, body, **{"If-Match": "stale"})
        assert stale.status_code == 412
        assert stale.json()["current_revision"] == item["revision"]
        assert stale.json()["reload_url"] == path
    response = post(
        client,
        signed_in,
        path + "/code",
        dict(revision=item["revision"], code="made-up"),
        **{"If-Match": item["etag"]},
    )
    assert response.status_code == 409 and response.json()["code"] == "code_not_requested"
    with engine.begin() as conn:
        conn.execute(
            t.runtime_signin_session.update().values(
                revision=t.runtime_signin_session.c.revision + 1,
                state="waiting",
                result_code="paste_code",
                checked_link="https://claude.ai/oauth/authorize",
            )
        )
    item = client.get(path).json()
    response = post(
        client,
        signed_in,
        path + "/code",
        dict(revision=item["revision"], code="has space"),
        **{"If-Match": item["etag"]},
    )
    assert response.status_code == 422 and response.json()["reasons"] == ["code_invalid"]
    assert (
        post(
            client, signed_in, path + "/cancel", dict(revision=item["revision"]), **{"If-Match": item["etag"]}
        ).status_code
        == 200
    )
    from aegisflow.runtime import account_signin as service

    with engine.begin() as conn:
        expired = service.create_session(
            conn,
            owner,
            "claude",
            "Expired",
            now=conn.scalar(select(func.clock_timestamp())) - timedelta(minutes=11),
        )
        conn.execute(
            update(t.runtime_signin_session)
            .where(t.runtime_signin_session.c.id == expired["id"])
            .values(
                state="waiting",
                revision=2,
                result_code="paste_code",
                checked_link="https://claude.ai/oauth/authorize",
            )
        )
        before = dict(
            conn.execute(
                select(t.runtime_signin_session).where(t.runtime_signin_session.c.id == expired["id"])
            )
            .mappings()
            .one()
        )
    path = BASE + "/" + expired["id"]
    view = client.get(path).json()
    assert view["state"] == "expired" and not view["codeRequested"]
    assert view["link"] is None and view["deviceCode"] is None
    assert client.get(BASE + "/current").json() == view
    with engine.connect() as conn:
        assert (
            dict(
                conn.execute(
                    select(t.runtime_signin_session).where(t.runtime_signin_session.c.id == expired["id"])
                )
                .mappings()
                .one()
            )
            == before
        )
    fresh = client.get(path).json()
    assert (
        post(
            client,
            signed_in,
            path + "/cancel",
            dict(revision=fresh["revision"]),
            **{"If-Match": fresh["etag"]},
        ).status_code
        == 200
    )
    closed = client.get(path).json()
    response = post(
        client, signed_in, path + "/cancel", dict(revision=closed["revision"]), **{"If-Match": closed["etag"]}
    )
    assert response.status_code == 409 and response.json()["code"] == "signin_closed"


def test_foreign_link_and_owner_filter(engine, client, signed_in, settings):
    from sqlalchemy import insert, update

    WorkerBox(engine, settings.data_dir)
    item = start(client, signed_in)
    path = BASE + "/" + item["id"]
    with engine.begin() as conn:
        conn.execute(
            update(t.runtime_signin_session).values(
                revision=t.runtime_signin_session.c.revision + 1,
                state="waiting",
                result_code="paste_code",
                checked_link="https://foreign.example/oauth",
            )
        )
    for url in (path, BASE + "/current"):
        view = client.get(url).json()
        assert view["link"] is None and view["resultCode"] == "link_rejected"
        assert "foreign.example" not in str(view)
    current = client.get(path).json()
    assert (
        post(
            client,
            signed_in,
            path + "/cancel",
            dict(revision=current["revision"]),
            **{"If-Match": current["etag"]},
        ).status_code
        == 200
    )
    other = uuid4().hex
    from aegisflow.runtime import account_signin as service

    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id=other, kind="owner", name="Other"))
        item = service.create_session(conn, other, "claude", "Other")
    item["etag"] = "unused"
    assert client.get(BASE + "/current").json() is None
    for identity in (item["id"], "missing"):
        assert client.get(BASE + "/" + identity).status_code == 404
        for action in ("code", "cancel"):
            body = dict(revision=1) | ({"code": "made-up"} if action == "code" else {})
            assert (
                post(
                    client,
                    signed_in,
                    BASE + "/" + identity + "/" + action,
                    body,
                    **{"If-Match": item["etag"]},
                ).status_code
                == 404
            )


def test_two_http_starts_race(engine, client, signed_in, settings, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from aegisflow.api import account_signin as api

    WorkerBox(engine, settings.data_dir)
    barrier = Barrier(2, timeout=5)
    original = api.s.create_session
    connections = []

    def synchronized(conn, *args, **kwargs):
        connections.append(conn)
        barrier.wait()
        return original(conn, *args, **kwargs)

    monkeypatch.setattr(api.s, "create_session", synchronized)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(
            pool.map(lambda _: post(client, signed_in, BASE, dict(cli="claude", label="Test")), range(2))
        )
    assert len({id(conn) for conn in connections}) == 2
    assert sorted(r.status_code for r in responses) == [201, 409]
    assert next(r for r in responses if r.status_code == 409).json()["code"] == "signin_busy"
    with engine.connect() as conn:
        assert len(conn.execute(select(t.runtime_signin_session)).all()) == 1


def routes():
    from fastapi.routing import APIRoute

    from aegisflow.api.account_signin import router

    result = []
    for route in router.routes:
        assert isinstance(route, APIRoute)
        assert route.methods
        result.extend(
            (method, route.path.replace("{identity}", "missing")) for method in sorted(route.methods)
        )
    return tuple(result)


@pytest.mark.parametrize("method,path", routes())
@pytest.mark.parametrize("kind", ("manager", "signed-out"))
def test_routes_deny_non_owner(client, signed_in, app, owner, method, path, kind):
    from aegisflow.api.security import require_actor
    from aegisflow.api.sessions import Actor

    if kind == "signed-out":
        client.cookies.clear()
    else:
        app.dependency_overrides[require_actor] = lambda: Actor(id=owner, kind="manager")
    assert client.request(method, path, headers=signed_in, json={}).status_code == (
        401 if kind == "signed-out" else 404
    )


@pytest.mark.parametrize("method,path", [r for r in routes() if r[0] == "POST"])
@pytest.mark.parametrize("bad", ("csrf", "origin"))
def test_routes_security(client, signed_in, method, path, bad):
    headers = signed_in | {"X-CSRF-Token" if bad == "csrf" else "Origin": "invalid"}
    assert client.request(method, path, headers=headers, json={}).status_code == 403


@pytest.mark.parametrize("cli", ("claude", "codex"))
def test_http_complete_signin_secret_and_identity(
    engine, client, signed_in, settings, tmp_path, caplog, monkeypatch, cli
):
    from tests.signin import complete_signin

    complete_signin(engine, client, signed_in, settings, tmp_path, caplog, monkeypatch, cli)


@pytest.mark.parametrize("mode", ("waiting", "checking", "restart"))
def test_http_cancel_and_worker_restart_clean_tree(
    engine, client, signed_in, settings, tmp_path, database_url, monkeypatch, mode
):
    from tests.signin import terminate_session

    terminate_session(engine, client, signed_in, settings, tmp_path, database_url, monkeypatch, mode)


def test_claude_device_method_is_closed(engine, client, signed_in, settings):
    WorkerBox(engine, settings.data_dir)
    response = post(client, signed_in, BASE, {"cli": "claude", "label": "Test", "method": "device"})
    assert response.status_code == 422
    assert response.json()["reasons"] == ["method_invalid"]
