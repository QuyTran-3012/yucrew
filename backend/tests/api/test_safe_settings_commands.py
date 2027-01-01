from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from sqlalchemy import select

from aegisflow.db import tables as t


def test_setting_round_trip_idempotency_audit_and_revision(client, signed_in, engine):
    url = "/api/v1/settings/timezone"
    initial = client.get(url)
    assert initial.status_code == 200
    assert initial.json()["revision"] == 0
    headers = signed_in | {"Idempotency-Key": "zone-one", "If-Match": initial.headers["etag"]}
    body = {"value": "UTC", "revision": 0}
    changed = client.post(url, json=body, headers=headers)
    assert changed.status_code == 200
    assert client.post(url, json=body, headers=headers).json() == changed.json()
    assert client.post(url, json=body | {"value": "Europe/Paris"}, headers=headers).status_code == 409
    assert client.get("/api/v1/settings").json()["timezone"] == "UTC"
    current = client.get(url)
    assert current.json()["revision"] == 1
    reset = client.post(
        url + "/default",
        json={"revision": 1},
        headers=signed_in | {"Idempotency-Key": "zone-reset", "If-Match": current.headers["etag"]},
    )
    assert reset.status_code == 200
    assert client.get(url).json()["revision"] == 2
    assert client.get("/api/v1/settings").json()["timezone"] != "UTC"
    assert client.post(url, json=body, headers=headers | {"Idempotency-Key": "old"}).status_code == 412
    with engine.connect() as conn:
        assert conn.execute(select(t.safe_setting).where(t.safe_setting.c.key == "timezone")).first() is None
        audits = (
            conn.execute(
                select(t.audit_log.c.detail)
                .where(t.audit_log.c.action == "settings.changed")
                .order_by(t.audit_log.c.id)
            )
            .scalars()
            .all()
        )
        assert [(a["old"], a["new"]) for a in audits] == [(None, "UTC"), ("UTC", None)]


def test_setting_rejects_unknown_bad_type_and_member(client, signed_in, app):
    from aegisflow.api.security import require_actor
    from aegisflow.api.sessions import Actor
    from aegisflow.db.engine import etag_of

    headers = signed_in | {"Idempotency-Key": "bad", "If-Match": etag_of("setting:dependencies", 0)}
    assert (
        client.post(
            "/api/v1/settings/unknown", json={"value": "on", "revision": 0}, headers=headers
        ).status_code
        == 404
    )
    bad = client.post("/api/v1/settings/dependencies", json={"value": True, "revision": 0}, headers=headers)
    assert bad.status_code == 422
    assert "dependencies" in bad.text
    app.dependency_overrides[require_actor] = lambda: Actor(id="member", kind="manager")
    try:
        assert (
            client.post(
                "/api/v1/settings/dependencies", json={"value": "on", "revision": 0}, headers=headers
            ).status_code
            == 404
        )
    finally:
        app.dependency_overrides.pop(require_actor, None)


def test_two_concurrent_writers_only_one_wins(client, signed_in):
    url = "/api/v1/settings/dependencies"
    etag = client.get(url).headers["etag"]
    barrier = Barrier(2, timeout=10)

    def change(n):
        barrier.wait()
        return client.post(
            url,
            json={"value": "on", "revision": 0},
            headers=signed_in | {"Idempotency-Key": f"race-setting-{n}", "If-Match": etag},
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(change, (1, 2))) == [200, 412]


def test_language_unset_and_invalid_values(client, signed_in):
    url = "/api/v1/settings/language"
    etag = client.get(url).headers["etag"]
    headers = signed_in | {"Idempotency-Key": "unset-language", "If-Match": etag}
    response = client.post(url, json={"value": None, "revision": 0}, headers=headers)
    assert response.status_code == 200
    assert client.get(url).json() == {
        "value": None,
        "revision": 1,
        "reason": None,
        "source": "owner",
        "changeable": True,
        "default": None,
        "changeAt": None,
        "requirements": [],
        "applied": [],
        "changes": [],
    }
    bad = client.post(
        "/api/v1/settings/timezone",
        json={"value": "No/Such_Zone", "revision": 0},
        headers=signed_in | {"Idempotency-Key": "bad-zone", "If-Match": "bad"},
    )
    assert bad.status_code == 422
    assert "timezone" in bad.text


def test_two_distinct_owners_race(client, signed_in, app, engine, settings):
    import hashlib
    from datetime import timedelta

    from fastapi.testclient import TestClient
    from sqlalchemy import insert

    from aegisflow.api.sessions import COOKIE, csrf_token

    token = "second-" + __import__("secrets").token_urlsafe(24)
    now = app.state.sessions.clock()
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id="other-owner", kind="owner", name="other"))
        conn.execute(
            insert(t.session).values(
                token_sha256=hashlib.sha256(token.encode()).hexdigest(),
                actor_id="other-owner",
                created_at=now,
                last_seen_at=now,
                expires_at=now + timedelta(hours=1),
            )
        )
    url = "/api/v1/settings/knowledge"
    etag = client.get(url).headers["etag"]
    barrier = Barrier(2, timeout=10)
    with TestClient(app, base_url=settings.console_origin) as other:
        other.cookies.set(COOKIE, token)

        def post(pair):
            chosen, headers, value = pair
            barrier.wait()
            return chosen.post(
                url,
                json={"value": value, "revision": 0},
                headers=headers | {"Idempotency-Key": "race-distinct", "If-Match": etag},
            ).status_code

        other_headers = {"Origin": settings.console_origin, "X-CSRF-Token": csrf_token(token)}
        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(post, ((client, signed_in, "on"), (other, other_headers, "off")))) == [
                200,
                412,
            ]


def test_knowledge_cannot_enable_uncertified_version(client, signed_in, app):
    from types import SimpleNamespace

    app.state.agent_bundle = SimpleNamespace(knowledge="off")
    app.state.settings = app.state.settings.model_copy(update={"knowledge": "on"})
    url = "/api/v1/settings/knowledge"
    response = client.post(
        url,
        json={"value": "on", "revision": 0},
        headers=signed_in | {"Idempotency-Key": "knowledge-on", "If-Match": client.get(url).headers["etag"]},
    )
    assert response.status_code == 200
    current = client.get(url).json()
    assert current["value"] == "off"
    assert current["reason"] == "locked_by_version"
    assert client.get("/api/v1/settings").json()["knowledge"] is False


def test_session_carries_default_language(client, signed_in, password, settings):
    assert client.get("/api/v1/session").json()["defaultLanguage"] is None
    url = "/api/v1/settings/language"
    response = client.post(
        url,
        json={"value": "vi", "revision": 0},
        headers=signed_in | {"Idempotency-Key": "session-vi", "If-Match": client.get(url).headers["etag"]},
    )
    assert response.status_code == 200
    assert client.get("/api/v1/session").json()["defaultLanguage"] == "vi"
    login = client.post(
        "/api/v1/session", json={"password": password}, headers={"Origin": settings.console_origin}
    )
    assert login.json()["defaultLanguage"] == "vi"


def test_manager_fix_setting_round_trip_and_validation(client, signed_in):
    url = "/api/v1/settings/manager_fix"
    initial = client.get(url)
    assert initial.status_code == 200
    assert initial.json()["value"] == {"enabled": True, "perTask": 3, "perRequest": 10}
    headers = signed_in | {"Idempotency-Key": "manager-setting", "If-Match": initial.headers["etag"]}
    value = {"enabled": False, "perTask": 2, "perRequest": 5}
    assert client.post(url, json={"value": value, "revision": 0}, headers=headers).status_code == 200
    assert client.get(url).json()["value"] == value
    assert client.get("/api/v1/settings").json()["managerFix"] == value
    bad = value | {"perTask": 6}
    assert client.post(url, json={"value": bad, "revision": 1}, headers=headers).status_code == 422


def test_manager_fix_accepts_put(client, signed_in):
    url = "/api/v1/settings/manager_fix"
    current = client.get(url)
    result = client.put(
        url,
        json={"value": {"enabled": True, "perTask": 1, "perRequest": 1}, "revision": 0},
        headers=signed_in | {"Idempotency-Key": "manager-put", "If-Match": current.headers["etag"]},
    )
    assert result.status_code == 200


def test_code_map_settings_round_trip_and_validation(client, signed_in, engine, app):
    from aegisflow.api.security import require_actor
    from aegisflow.api.sessions import Actor

    for key, value, invalid in (
        ("code_map_prompt", "on", (True, "yes")),
        ("code_map_prompt_tokens", 25, (0, 1501, True, "25")),
    ):
        url = f"/api/v1/settings/{key}"
        initial = client.get(url)
        assert initial.status_code == 200
        headers = signed_in | {"Idempotency-Key": f"map-{key}", "If-Match": initial.headers["etag"]}
        for bad in invalid:
            assert client.post(url, json={"value": bad, "revision": 0}, headers=headers).status_code == 422
        body = {"value": value, "revision": 0}
        assert client.post(url, json=body, headers=headers).status_code == 200
        assert client.post(url, json=body, headers=headers).status_code == 200
        other = "off" if key == "code_map_prompt" else 26
        assert client.post(url, json=body | {"value": other}, headers=headers).status_code == 409
        assert client.post(url, json=body | {"value": invalid[0]}, headers=headers).status_code == 422
        app.dependency_overrides[require_actor] = lambda: Actor(id="member", kind="manager")
        try:
            assert client.get(url).status_code == 404
            assert client.post(url, json=body, headers=headers).status_code == 404
        finally:
            app.dependency_overrides.pop(require_actor, None)
        current = client.get(url)
        assert current.json()["value"] == value
        assert current.json()["source"] == "owner"
        assert client.post(url, json=body, headers=headers | {"Idempotency-Key": "stale"}).status_code == 412
        assert (
            client.post(
                url + "/default",
                json={"revision": 1},
                headers=signed_in | {"Idempotency-Key": f"reset-{key}", "If-Match": current.headers["etag"]},
            ).status_code
            == 200
        )
        assert client.get(url).json()["source"] != "owner"
        with engine.connect() as conn:
            audits = (
                conn.execute(
                    select(t.audit_log.c.detail)
                    .where(
                        t.audit_log.c.action == "settings.changed",
                        t.audit_log.c.detail["key"].astext == key,
                    )
                    .order_by(t.audit_log.c.id)
                )
                .scalars()
                .all()
            )
        assert [(row["old"], row["new"]) for row in audits] == [(None, value), (value, None)]
