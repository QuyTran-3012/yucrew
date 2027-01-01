import hashlib
import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from sqlalchemy import JSON, select

from aegisflow.db import tables as t

ORIGIN = "https://console.yucrew.localhost:8443"
LOCAL = "/api/v1/session/local"
SETTING = "/api/v1/password-login"
DIRECT = {"Origin": ORIGIN, "X-YuCrew-Path": "direct"}


def change(client, csrf, required, password=None):
    current = client.get(SETTING)
    return client.post(
        SETTING,
        json={"required": required, "revision": current.json()["revision"], "password": password},
        headers={
            "Origin": ORIGIN,
            "X-CSRF-Token": csrf,
            "If-Match": current.headers["etag"],
            "Idempotency-Key": uuid.uuid4().hex,
        },
    )


def signin(client, password):
    return client.post("/api/v1/session", json={"password": password}, headers={"Origin": ORIGIN}).json()[
        "csrfToken"
    ]


def put_value(engine, value):
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    with engine.begin() as conn:
        stmt = pg_insert(t.safe_setting).values(
            key="password_login", value=JSON.NULL if value is None else value, revision=1, changed_by="test"
        )
        conn.execute(
            stmt.on_conflict_do_update(
                index_elements=[t.safe_setting.c.key], set_={"value": stmt.excluded.value}
            )
        )


def test_default_and_invalid_values_require_password(client, engine, owner, password):
    csrf = signin(client, password)
    assert client.get(SETTING).json()["required"] is True
    for value in ({}, {"required": 0}, {"required": False, "extra": 1}, "off", None):
        put_value(engine, value)
        assert client.get(SETTING).json()["required"] is True
        assert client.post(LOCAL, headers=DIRECT).json()["code"] == "password_required"
    assert csrf


def test_off_requires_password_throttles_and_no_secret_is_stored(client, engine, owner, password, caplog):
    csrf = signin(client, password)
    assert change(client, csrf, False).status_code == 422
    wrong = password + "wrong"
    for _ in range(5):
        response = change(client, csrf, False, wrong)
        assert (response.status_code, response.json()["code"]) == (401, "invalid_credentials")
    assert change(client, csrf, False, password).status_code == 429
    with engine.connect() as conn:
        saved = str(conn.execute(select(t.audit_log)).all()) + str(
            conn.execute(select(t.idempotency_record)).all()
        )
    assert (
        password not in saved
        and wrong not in saved
        and password not in caplog.text
        and wrong not in caplog.text
    )
    assert client.get(SETTING).json()["required"] is True


def test_local_signin_and_revoke_only_passwordless(client, engine, owner, password):
    csrf = signin(client, password)
    password_cookie = client.cookies.get("__Host-aegisflow")
    response = change(client, csrf, False, password)
    assert response.status_code == 200, response.text
    assert client.get(LOCAL, headers={"X-YuCrew-Path": "direct"}).json() == {"available": True}
    client.cookies.clear()
    response = client.post(LOCAL, headers=DIRECT)
    assert response.status_code == 200, response.text
    local_cookie = client.cookies.get("__Host-aegisflow")
    assert local_cookie != password_cookie
    assert "max-age=2592000" in response.headers["set-cookie"].lower()
    with engine.connect() as conn:
        assert conn.scalar(select(t.session.c.passwordless).where(t.session.c.passwordless.is_(True))) is True
    assert client.get("/api/v1/session").status_code == 200
    client.cookies.clear()
    client.cookies.set("__Host-aegisflow", password_cookie)
    csrf = client.get("/api/v1/session").json()["csrfToken"]
    assert change(client, csrf, True).status_code == 200
    assert client.get("/api/v1/session").status_code == 200
    client.cookies.clear()
    client.cookies.set("__Host-aegisflow", local_cookie)
    assert client.get("/api/v1/session").status_code == 401
    with engine.connect() as conn:
        rows = conn.execute(
            select(t.audit_log.c.detail).where(t.audit_log.c.action == "settings.changed")
        ).all()
    assert len(rows) == 2 and password not in json.dumps([r.detail for r in rows])


def test_local_signin_reuses_live_passwordless_session_and_keeps_cookie_expiry(
    client, engine, clock, owner, password
):
    csrf = signin(client, password)
    assert change(client, csrf, False, password).status_code == 200
    logout = client.delete("/api/v1/session", headers={"Origin": ORIGIN, "X-CSRF-Token": csrf})
    assert logout.status_code == 204
    client.cookies.clear()
    first = client.post(LOCAL, headers=DIRECT)
    assert first.status_code == 200
    token = first.headers["set-cookie"].split("=", 1)[1].split(";", 1)[0]
    clock.advance(days=10)
    second = client.post(LOCAL, headers=DIRECT)
    assert second.status_code == 200
    assert second.headers["set-cookie"].split("=", 1)[1].split(";", 1)[0] == token
    assert second.json() == first.json()
    assert "max-age=1728000" in second.headers["set-cookie"].lower()
    assert client.get("/api/v1/session").status_code == 200
    with engine.connect() as conn:
        rows = conn.execute(select(t.session)).all()
    live_rows = [row for row in rows if row.revoked_at is None]
    assert len(live_rows) == 1
    local = live_rows[0]
    assert local.passwordless
    assert local.revoked_at is None and local.token_sha256
    assert local.last_seen_at == clock.now


@pytest.mark.parametrize("state", ["expired", "revoked", "idle", "password"])
def test_local_signin_replaces_non_reusable_presented_session(client, engine, clock, owner, password, state):
    csrf = signin(client, password)
    first_token = client.cookies.get("__Host-aegisflow", domain="console.yucrew.localhost")
    if state == "password":
        presented = first_token
        assert change(client, csrf, False, password).status_code == 200
    else:
        assert change(client, csrf, False, password).status_code == 200
        client.cookies.clear()
        assert client.post(LOCAL, headers=DIRECT).status_code == 200
        presented = client.cookies.get("__Host-aegisflow", domain="console.yucrew.localhost")
        with engine.begin() as conn:
            values = {"revoked_at": clock.now} if state == "revoked" else {}
            if state == "expired":
                values["expires_at"] = clock.now
            if state == "idle":
                values["last_seen_at"] = clock.now - timedelta(days=31)
            if values:
                conn.execute(
                    t.session.update()
                    .where(t.session.c.token_sha256 == hashlib.sha256(presented.encode()).hexdigest())
                    .values(**values)
                )
    client.cookies.clear()
    client.cookies.set("__Host-aegisflow", presented, domain="console.yucrew.localhost", path="/")
    replacement = client.post(LOCAL, headers=DIRECT)
    assert replacement.status_code == 200
    replacement_token = replacement.headers["set-cookie"].split("=", 1)[1].split(";", 1)[0]
    assert replacement_token != presented
    assert client.get("/api/v1/session").status_code == 200
    with engine.connect() as conn:
        old = conn.execute(
            select(t.session).where(
                t.session.c.token_sha256 == hashlib.sha256(presented.encode()).hexdigest()
            )
        ).one()
    assert old.revoked_at is not None


def test_two_simultaneous_local_signins_reuse_the_same_live_session(client, app, engine, owner, password):
    csrf = signin(client, password)
    assert change(client, csrf, False, password).status_code == 200
    client.cookies.clear()
    assert client.post(LOCAL, headers=DIRECT).status_code == 200
    token = client.cookies.get("__Host-aegisflow", domain="console.yucrew.localhost")
    store = app.state.sessions
    start = threading.Barrier(2)

    def call():
        start.wait(timeout=5)
        return store.local_login(token)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = [future.result(timeout=10) for future in (pool.submit(call), pool.submit(call))]
    assert first is not None and second is not None
    assert first[0] == second[0] == token
    with engine.connect() as conn:
        rows = conn.execute(select(t.session).where(t.session.c.passwordless.is_(True))).all()
    assert len(rows) == 1 and rows[0].revoked_at is None


@pytest.mark.parametrize(
    "header",
    [
        "X-Forwarded-For",
        "X-Forwarded-Host",
        "X-Real-IP",
        "Forwarded",
        "CF-Connecting-IP",
        "CF-Ray",
        "True-Client-IP",
    ],
)
def test_forwarded_headers_are_refused(client, engine, owner, header):
    put_value(engine, {"required": False})
    response = client.post(LOCAL, headers=DIRECT | {header: "present"})
    assert (response.status_code, response.json()["code"]) == (403, "password_required")
    assert client.get(LOCAL, headers={"X-YuCrew-Path": "direct", header: "present"}).json() == {
        "available": False
    }


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": ORIGIN},
        {"Origin": ORIGIN, "X-YuCrew-Path": "forwarded"},
        [("Origin", ORIGIN), ("X-YuCrew-Path", "direct"), ("X-YuCrew-Path", "direct")],
        {"X-YuCrew-Path": "direct"},
        {"Origin": "https://foreign.example", "X-YuCrew-Path": "direct"},
        {"Origin": ORIGIN, "X-YuCrew-Path": "direct", "Host": "foreign.example"},
    ],
)
def test_bad_marker_origin_or_host_refused(client, engine, owner, headers):
    put_value(engine, {"required": False})
    response = client.post(LOCAL, headers=headers)
    assert (response.status_code, response.json()["code"]) == (403, "password_required")


def test_no_owner_and_public_console_refused(client, engine, app):
    put_value(engine, {"required": False})
    assert client.post(LOCAL, headers=DIRECT).json()["code"] == "password_required"
    app.state.settings = app.state.settings.model_copy(update={"console_origin": "https://public.example"})
    assert client.get(LOCAL, headers={"X-YuCrew-Path": "direct"}).json() == {"available": False}
    assert client.post(LOCAL, headers=DIRECT).json()["code"] == "password_required"


def test_generic_setting_endpoint_cannot_write_password_login(client, owner, password):
    csrf = signin(client, password)
    response = client.post(
        "/api/v1/settings/password_login",
        json={"value": {"required": False}, "revision": 0},
        headers={"Origin": ORIGIN, "X-CSRF-Token": csrf, "Idempotency-Key": "generic", "If-Match": '"x"'},
    )
    assert response.status_code == 404
    assert client.get(SETTING).json()["required"] is True


def test_public_origin_refused_even_with_owner(engine, settings, clock, owner):
    from fastapi.testclient import TestClient

    from aegisflow.api.app import create_app

    put_value(engine, {"required": False})
    public_origin = "https://public.example"
    public_settings = settings.model_copy(update={"console_origin": public_origin})
    app = create_app(public_settings, engine, clock=clock)
    with TestClient(app, base_url=public_origin) as client:
        headers = {"Origin": public_origin, "X-YuCrew-Path": "direct"}
        assert client.post(LOCAL, headers=headers).json()["code"] == "password_required"
        assert client.get(LOCAL, headers=headers).json() == {"available": False}


def test_request_requires_session_origin_and_csrf(client, owner, password):
    assert (
        client.post(
            SETTING, json={"required": False, "revision": 0, "password": password}, headers={"Origin": ORIGIN}
        ).status_code
        == 401
    )
    signin(client, password)
    assert (
        client.post(
            SETTING, json={"required": False, "revision": 0, "password": password}, headers={"Origin": ORIGIN}
        ).status_code
        == 403
    )


def test_password_not_in_response_or_storage_on_success(client, engine, owner, password, caplog):
    csrf = signin(client, password)
    response = change(client, csrf, False, password)
    assert response.status_code == 200
    assert password not in response.text and password not in caplog.text
    excessive = password * 100
    invalid = change(client, csrf, False, excessive)
    assert invalid.status_code == 422 and excessive not in invalid.text and excessive not in caplog.text
    with engine.connect() as conn:
        saved = str(conn.execute(select(t.audit_log)).all()) + str(
            conn.execute(select(t.idempotency_record)).all()
        )
    assert password not in saved


def test_failed_setting_and_login_share_throttle(client, owner, password):
    csrf = signin(client, password)
    for _ in range(4):
        assert change(client, csrf, False, password + "x").status_code == 401
    assert (
        client.post(
            "/api/v1/session", json={"password": password + "x"}, headers={"Origin": ORIGIN}
        ).status_code
        == 401
    )
    assert change(client, csrf, False, password).status_code == 429


def test_unreadable_setting_defaults_to_required():
    from unittest.mock import create_autospec

    from sqlalchemy import Connection
    from sqlalchemy.exc import SQLAlchemyError

    from aegisflow.api.sessions import password_required

    conn = create_autospec(Connection, instance=True)
    conn.scalar.side_effect = SQLAlchemyError()
    assert password_required(conn) is True


def test_info_refuses_foreign_origin(client, engine, owner):
    put_value(engine, {"required": False})
    assert client.get(
        LOCAL, headers={"Origin": "https://foreign.example", "X-YuCrew-Path": "direct"}
    ).json() == {"available": False}


def test_setting_etag_and_idempotency(client, owner, password):
    csrf = signin(client, password)
    snapshot = client.get(SETTING)
    headers = {
        "Origin": ORIGIN,
        "X-CSRF-Token": csrf,
        "Idempotency-Key": "same-key",
        "If-Match": snapshot.headers["etag"],
    }
    body = {"required": False, "revision": snapshot.json()["revision"], "password": password}
    first = client.post(SETTING, json=body, headers=headers)
    assert first.status_code == 200
    replay = client.post(SETTING, json=body, headers=headers)
    assert replay.status_code == 200 and replay.json() == first.json()
    conflict = client.post(SETTING, json={**body, "required": True}, headers=headers)
    assert conflict.status_code == 409
    stale = client.post(
        SETTING, json={**body, "required": True}, headers={**headers, "Idempotency-Key": "other-key"}
    )
    assert stale.status_code == 412


def test_passwordless_caller_is_revoked_when_enabling(client, owner, password):
    csrf = signin(client, password)
    assert change(client, csrf, False, password).status_code == 200
    client.cookies.clear()
    local = client.post(LOCAL, headers=DIRECT)
    assert local.status_code == 200
    assert change(client, local.json()["csrfToken"], True).status_code == 200
    assert client.get("/api/v1/session").status_code == 401
    assert client.post(LOCAL, headers=DIRECT).json()["code"] == "password_required"


def test_terminal_change_invalidates_previous_setting_revision(client, engine, owner, password):
    from aegisflow.admin.cli import password_login

    csrf = signin(client, password)
    previous = client.get(SETTING)
    password_login(engine, "off")
    current = client.get(SETTING)
    assert current.json()["revision"] > previous.json()["revision"]
    response = client.post(
        SETTING,
        json={"required": True, "revision": previous.json()["revision"]},
        headers={
            "Origin": ORIGIN,
            "X-CSRF-Token": csrf,
            "If-Match": previous.headers["etag"],
            "Idempotency-Key": uuid.uuid4().hex,
        },
    )
    assert response.json()["kind"] == "stale"
