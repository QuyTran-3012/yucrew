import asyncio
import hashlib
import hmac
import json
import logging
import secrets
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Annotated

import pytest
from fastapi import Depends
from fastapi.routing import iter_route_contexts
from fastapi.testclient import TestClient
from sqlalchemy import event, func, insert, select, text, update
from starlette.responses import PlainTextResponse

from aegisflow.api.errors import ApiError
from aegisflow.api.security import Actor, require_actor, require_project, writer
from aegisflow.db import tables

COOKIE = "__Host-aegisflow"
SESSION = "/api/v1/session"
ORIGIN = "https://console.yucrew.localhost:8443"
PUBLIC = {
    ("POST", SESSION),
    ("GET", SESSION),
    ("GET", "/healthz"),
    ("GET", SESSION + "/local"),
    ("POST", SESSION + "/local"),
}


def login(client, password, origin: str | None = ORIGIN):
    headers = {} if origin is None else {"Origin": origin}
    return client.post(SESSION, json={"password": password}, headers=headers)


def write_headers(csrf: str, origin: str | None = ORIGIN) -> dict[str, str]:
    headers = {"X-CSRF-Token": csrf}
    if origin is not None:
        headers["Origin"] = origin
    return headers


def set_cookie(client, token: str) -> None:
    client.cookies.clear()
    client.cookies.set(COOKIE, token)


def session_rows(db):
    db.rollback()  # đọc dữ liệu mới nhất
    return db.execute(select(tables.session).order_by(tables.session.c.created_at)).all()


def sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def assert_error(response, status: int, code: str) -> None:
    body = response.json()
    assert (response.status_code, body["code"]) == (status, code), body
    assert set(body) == {"code", "message", "trace_id"}
    assert body["message"] and body["trace_id"]


def test_session_defaults_last_thirty_days():
    from aegisflow.api.sessions import IDLE_TIMEOUT, MAX_AGE

    assert IDLE_TIMEOUT == timedelta(days=30)
    assert MAX_AGE == timedelta(days=30)


def test_session_cookie_has_remaining_lifetime(client, owner, password):
    response = login(client, password)
    assert "max-age=2592000" in response.headers["set-cookie"].lower()


def test_session_cookie_lifetime_accounts_for_elapsed_login(app, client, clock, owner, password, monkeypatch):
    verify = app.state.sessions._verify

    def slow_verify(hashed, secret):
        clock.advance(seconds=12)
        return verify(hashed, secret)

    monkeypatch.setattr(app.state.sessions, "_verify", slow_verify)
    response = login(client, password)
    assert "max-age=2591988" in response.headers["set-cookie"].lower()


def test_session_survives_day_29_but_not_day_31(client, clock, owner, password):
    login(client, password)
    clock.advance(days=29)
    assert client.get(SESSION).status_code == 200
    clock.advance(days=2)
    assert_error(client.get(SESSION), 401, "unauthorized")


def test_login_sets_host_only_secure_cookie(client, db, owner, password):
    response = login(client, password)
    assert response.status_code == 200
    header = response.headers["set-cookie"]
    name, _, token = header.split(";")[0].partition("=")
    attributes = {part.strip().lower() for part in header.split(";")[1:]}
    assert name == COOKIE
    assert attributes == {"secure", "httponly", "samesite=lax", "path=/", "max-age=2592000"}
    assert len(token) >= 43  # 32 byte base64url
    [row] = session_rows(db)
    assert row.token_sha256 == sha256(token)
    assert token not in str(row)
    body = response.json()
    assert body == {
        "actor": {"id": owner, "kind": "owner"},
        "csrfToken": hmac.new(token.encode(), b"csrf", hashlib.sha256).hexdigest(),
        "defaultLanguage": None,
    }
    current = client.get(SESSION)
    assert (current.status_code, current.json()) == (200, body)


def test_session_without_cookie_is_401(client, owner):
    assert_error(client.get(SESSION), 401, "unauthorized")
    set_cookie(client, secrets.token_urlsafe(32))
    assert_error(client.get(SESSION), 401, "unauthorized")


def test_login_rotates_session_and_revokes_the_presented_one(client, db, owner, password):
    login(client, password)
    first = client.cookies[COOKIE]
    login(client, password)
    second = client.cookies[COOKIE]
    assert first != second
    old, new = session_rows(db)
    assert (old.token_sha256, new.token_sha256) == (sha256(first), sha256(second))
    assert old.revoked_at is not None and new.revoked_at is None
    set_cookie(client, first)
    assert_error(client.get(SESSION), 401, "unauthorized")


def test_failed_login_keeps_the_presented_session(client, owner, password):
    login(client, password)
    assert login(client, password + "x").status_code == 401
    assert client.get(SESSION).status_code == 200


def test_replayed_cookie_after_logout_is_rejected_and_writes_nothing(client, db, owner, password, clock):
    csrf = login(client, password).json()["csrfToken"]
    token = client.cookies[COOKIE]
    response = client.delete(SESSION, headers=write_headers(csrf))
    assert response.status_code == 204
    name, *attributes = [part.strip() for part in response.headers["set-cookie"].split(";")]
    assert name == f'{COOKIE}=""'
    cleared = {key.lower(): value.lower() for key, _, value in (a.partition("=") for a in attributes)}
    assert cleared.pop("expires")
    assert cleared == {"max-age": "0", "path": "/", "secure": "", "httponly": "", "samesite": "lax"}
    before = session_rows(db)
    clock.advance(minutes=1)
    set_cookie(client, token)
    assert_error(client.get(SESSION), 401, "unauthorized")
    assert_error(client.delete(SESSION, headers=write_headers(csrf)), 401, "unauthorized")
    assert session_rows(db) == before


@pytest.mark.parametrize(
    "origin",
    [
        None,
        "null",
        "https://x.preview.yucrew.localhost:8444",
        "http://console.yucrew.localhost:8443",
        "https://console.yucrew.localhost",
    ],
)
def test_write_requires_exact_origin(client, db, owner, password, origin):
    assert_error(login(client, password, origin), 403, "invalid_origin")
    assert session_rows(db) == []
    csrf = login(client, password).json()["csrfToken"]
    assert_error(client.delete(SESSION, headers=write_headers(csrf, origin)), 403, "invalid_origin")
    [row] = session_rows(db)
    assert row.revoked_at is None


def test_write_requires_csrf_token_of_this_session(client, db, owner, password):
    other = login(client, password).json()["csrfToken"]
    client.cookies.clear()
    csrf = login(client, password).json()["csrfToken"]
    token = client.cookies[COOKIE]
    for wrong in (None, "", other, token, "é" * 64):
        headers: dict = {"Origin": ORIGIN}
        if wrong is not None:
            headers["X-CSRF-Token"] = wrong.encode("latin-1")
        assert_error(client.delete(SESSION, headers=headers), 403, "invalid_csrf")
    assert all(row.revoked_at is None for row in session_rows(db))
    assert client.delete(SESSION, headers=write_headers(csrf)).status_code == 204


def test_idle_and_absolute_expiry(client, clock, owner, password):
    login(client, password)
    clock.advance(days=30)
    assert_error(client.get(SESSION), 401, "unauthorized")

    login(client, password)
    for _ in range(29):
        clock.advance(days=1)
        assert client.get(SESSION).status_code == 200
    clock.advance(days=1)
    assert_error(client.get(SESSION), 401, "unauthorized")


def test_lifetimes_and_window_are_injectable(settings, engine, db, clock, owner, password):
    from aegisflow.api.app import create_app

    app = create_app(
        settings,
        engine,
        clock=clock,
        idle_timeout=timedelta(seconds=10),
        max_age=timedelta(seconds=25),
        throttle_window=timedelta(seconds=5),
    )
    with TestClient(app, base_url=ORIGIN) as client:
        login(client, password)
        clock.advance(seconds=10)
        assert client.get(SESSION).status_code == 401
        login(client, password)
        for _ in range(2):
            clock.advance(seconds=9)
            assert client.get(SESSION).status_code == 200
        clock.advance(seconds=7)
        assert client.get(SESSION).status_code == 401
        for _ in range(5):
            login(client, "wrong-" + password)
        assert login(client, password).status_code == 429
        clock.advance(seconds=5)
        assert login(client, password).status_code == 200


def test_wrong_passwords_throttle_and_success_resets(client, db, clock, owner, password):
    wrong = "wrong-" + password
    for _ in range(4):
        assert_error(login(client, wrong), 401, "invalid_credentials")
    assert login(client, password).status_code == 200  # đúng thì đếm lại từ đầu
    for _ in range(5):
        assert_error(login(client, wrong), 401, "invalid_credentials")
    assert_error(login(client, password), 429, "login_throttled")
    clock.advance(seconds=59)
    assert_error(login(client, wrong), 429, "login_throttled")  # thử khi đang khóa không gia hạn
    clock.advance(seconds=1)
    assert_error(login(client, wrong), 401, "invalid_credentials")  # hết khóa: đủ năm lượt mới
    assert login(client, password).status_code == 200
    db.rollback()
    row = db.execute(select(tables.login_throttle)).one()
    assert (row.failures, row.blocked_until) == (0, None)


def test_throttled_login_reports_remaining_whole_seconds(client, clock, owner, password):
    for _ in range(5):
        assert login(client, "wrong-" + password).status_code == 401
    clock.advance(seconds=59, milliseconds=500)
    response = login(client, password)
    assert response.status_code == 429
    assert response.headers["Retry-After"] == "1"


def test_parallel_wrong_passwords_cannot_outrun_the_throttle(client, db, owner, password):
    with ThreadPoolExecutor(max_workers=10) as pool:
        codes = list(pool.map(lambda _: login(client, "wrong-" + password).status_code, range(10)))
    assert sorted(codes) == [401] * 5 + [429] * 5
    assert db.scalar(select(tables.login_throttle.c.failures)) == 5


@pytest.mark.production_argon2
def test_login_without_owner_looks_the_same_and_costs_one_verification(client, password, monkeypatch):
    from argon2 import PasswordHasher

    verified = []
    original = PasswordHasher.verify

    def spy(self, hashed, secret):
        verified.append(hashed)
        return original(self, hashed, secret)

    monkeypatch.setattr(PasswordHasher, "verify", spy)
    assert_error(login(client, password), 401, "invalid_credentials")
    assert len(verified) == 1
    # cùng tham số với hash thật nên tốn như nhau
    assert verified[0].split("$")[:4] == PasswordHasher().hash("x").split("$")[:4]


@pytest.mark.parametrize(
    "host",
    [
        "evil.example",
        "127.0.0.1:8100",
        "console.yucrew.localhost.evil.example",
        "user@console.yucrew.localhost",
        "console.yucrew.localhost:abc",
        "",
    ],
)
def test_unknown_host_is_rejected(client, db, owner, password, host):
    for response in (
        client.get("/healthz", headers={"Host": host}),
        client.get(SESSION, headers={"Host": host}),
        client.post(SESSION, json={"password": password}, headers={"Host": host, "Origin": ORIGIN}),
    ):
        assert_error(response, 400, "invalid_host")
    assert session_rows(db) == []


@pytest.mark.parametrize("host", ["console.yucrew.localhost", "Console.YuCrew.localhost:8443"])
def test_console_hostname_is_accepted(client, host):
    response = client.get("/healthz", headers={"Host": host})
    assert (response.status_code, response.json()) == (200, {"status": "ok"})


def test_docs_and_openapi_are_not_served_without_session(client, owner, password):
    for path in ("/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect", "/nope"):
        assert_error(client.get(path), 401, "unauthorized")
    login(client, password)
    for path in ("/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect", "/nope"):
        assert_error(client.get(path), 404, "not_found")


def _calls(dependant):
    for child in dependant.dependencies:
        yield child.call
        yield from _calls(child)


def test_every_route_requires_a_session_and_every_write_uses_writer(app, client):
    contexts = list(iter_route_contexts(app.routes))
    seen = set()
    for context in contexts:
        path, methods = context.path, context.methods
        assert path and methods, f"unexpected route type: {context}"
        for method in methods:
            seen.add((method, path))
            if (method, path) not in PUBLIC:
                url = path.replace("{", "").replace("}", "")
                response = client.request(method, url, headers={"Origin": ORIGIN})
                assert response.status_code == 401, (method, path)
            if method not in ("GET", "HEAD") and (method, path) not in {
                ("POST", SESSION),
                ("POST", SESSION + "/local"),
            }:
                assert writer in _calls(context.dependant), (method, path)
    assert seen >= PUBLIC | {("DELETE", SESSION)}


def test_require_project_hides_foreign_and_missing_projects(engine, make_project, owner):
    mine, other = make_project("mine"), make_project("other")
    with engine.begin() as connection:
        connection.execute(insert(tables.project_member).values(project_id=mine, actor_id=owner))
    actor = Actor(id=owner, kind="owner")
    with engine.connect() as connection:
        require_project(actor, mine, connection)
        errors = []
        for project_id in (other, uuid.uuid4().hex):
            with pytest.raises(ApiError) as caught:
                require_project(actor, project_id, connection)
            errors.append((caught.value.status, caught.value.code, caught.value.message))
    assert errors[0] == errors[1] and errors[0][:2] == (404, "not_found")


def test_errors_and_logs_never_contain_the_password_or_token(app, client, owner, password, caplog):
    def boom(actor: Annotated[Actor, Depends(require_actor)]):
        raise RuntimeError(f"{password} {client.cookies[COOKIE]}")

    app.add_api_route("/boom", boom)
    caplog.set_level(logging.DEBUG)
    bodies = []
    for payload in (
        {"password": password, "extra": password},
        {"password": [password]},
        {"password": password * 100},
        {"wrong": password},
    ):
        response = client.post(SESSION, json=payload, headers={"Origin": ORIGIN})
        assert_error(response, 422, "invalid_request")
        bodies.append(response.text)
    broken = client.post(
        SESSION,
        content=f'{{"password": "{password}"',
        headers={"Origin": ORIGIN, "Content-Type": "application/json"},
    )
    assert_error(broken, 422, "invalid_request")
    bodies.append(broken.text)
    bodies.append(login(client, password + "x").text)
    assert login(client, password).status_code == 200
    token = client.cookies[COOKIE]
    crashed = client.get("/boom")
    assert_error(crashed, 500, "internal_error")
    bodies.append(crashed.text)
    assert "RuntimeError" in caplog.text and crashed.json()["trace_id"] in caplog.text
    everything = caplog.text + "".join(bodies)
    assert password not in everything and token not in everything


def test_surrogate_password_is_a_plain_failure(client, db, owner):
    response = client.post(
        SESSION,
        content=json.dumps({"password": "\ud800" * 12}),
        headers={"Origin": ORIGIN, "Content-Type": "application/json"},
    )
    assert_error(response, 422, "invalid_request")


def test_wrong_method_is_a_json_error_that_keeps_allow(client, owner, password):
    csrf = login(client, password).json()["csrfToken"]
    response = client.put(SESSION, headers=write_headers(csrf))
    assert_error(response, 405, "method_not_allowed")
    assert response.headers["allow"]


def test_api_error_carries_extra_fields(app, client, owner, password):
    def stale(actor: Annotated[Actor, Depends(require_actor)]):
        raise ApiError(412, "stale", "Changed", current_revision=3)

    app.add_api_route("/stale", stale)
    login(client, password)
    body = client.get("/stale").json()
    assert body.pop("trace_id")
    assert body == {"code": "stale", "message": "Changed", "current_revision": 3}


def test_create_app_does_not_migrate(settings, engine, db, monkeypatch):
    from aegisflow.api.app import create_app
    from aegisflow.db import migrate

    monkeypatch.setattr(migrate, "migrate", lambda *a, **k: pytest.fail("migrated"))
    create_app(settings, engine)
    assert db.scalar(select(func.count()).select_from(tables.session)) == 0


def drive(app, method, path, headers: dict[str, str], chunks: list[bytes]):
    """Gọi thẳng ASGI để đếm số lần body bị đọc và gửi body nhiều mảnh không có Content-Length."""
    pending = [
        {"type": "http.request", "body": chunk, "more_body": index < len(chunks) - 1}
        for index, chunk in enumerate(chunks)
    ]
    reads, sent = [], []

    async def receive():
        reads.append(None)
        return pending.pop(0) if pending else {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    raw = {"host": "console.yucrew.localhost:8443", "content-type": "application/json"} | headers
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "https",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(key.encode(), value.encode("latin-1")) for key, value in raw.items()],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 8100),
    }
    asyncio.run(app(scope, receive, send))
    body = b"".join(message.get("body", b"") for message in sent[1:])
    return sent[0]["status"], json.loads(body), len(reads)


def signed_in(client, password) -> dict[str, str]:
    """Header ghi hợp lệ cho drive()."""
    csrf = login(client, password).json()["csrfToken"]
    return {"cookie": f"{COOKIE}={client.cookies[COOKIE]}", "origin": ORIGIN, "x-csrf-token": csrf}


@pytest.mark.parametrize(
    ("change", "status", "code"),
    [
        ({"origin": "https://evil.example"}, 403, "invalid_origin"),
        ({"x-csrf-token": "wrong"}, 403, "invalid_csrf"),
        ({"cookie": ""}, 401, "unauthorized"),
    ],
)
def test_refused_write_never_reads_the_body(app, client, owner, password, change, status, code):
    headers = signed_in(client, password) | change
    for method, path in (("DELETE", SESSION), ("POST", "/api/v1/anything")):
        got, body, reads = drive(app, method, path, headers, [b"{bad"])
        assert (got, body["code"], reads) == (status, code, 0)


def test_refused_login_never_reads_the_body(app, db, owner):
    got, body, reads = drive(app, "POST", SESSION, {"origin": "https://evil.example"}, [b"{bad"])
    assert (got, body["code"], reads) == (403, "invalid_origin", 0)


def test_malformed_json_is_checked_after_origin_and_csrf(app, client, db, owner, password):
    @app.post("/api/v1/echo")
    def echo(body: dict, actor: Annotated[Actor, Depends(writer)]):
        return body

    good = signed_in(client, password)
    for change, status, code in (
        ({"Origin": "https://evil.example"}, 403, "invalid_origin"),
        ({"X-CSRF-Token": "wrong"}, 403, "invalid_csrf"),
        ({}, 422, "invalid_request"),
    ):
        headers = write_headers(good["x-csrf-token"]) | {"Content-Type": "application/json"} | change
        assert_error(client.post("/api/v1/echo", content="{bad", headers=headers), status, code)


def test_unsafe_methods_need_origin_and_csrf_even_without_writer(app, client, owner, password):
    app.add_api_route("/api/v1/bare", lambda: {}, methods=["POST", "PUT", "PATCH", "DELETE"])
    headers = signed_in(client, password)
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        assert_error(client.request(method, "/api/v1/bare"), 403, "invalid_origin")
        assert_error(client.request(method, "/api/v1/bare", headers={"Origin": ORIGIN}), 403, "invalid_csrf")
        ok = client.request(method, "/api/v1/bare", headers=write_headers(headers["x-csrf-token"]))
        assert ok.status_code == 200


@pytest.fixture
def small_app(settings, engine, db, clock):
    from aegisflow.api.app import create_app

    return create_app(settings, engine, clock=clock, max_body_bytes=200)


def test_body_over_the_cap_is_refused(small_app, db, owner, password):
    headers = {"origin": ORIGIN}
    exact = json.dumps({"password": password}).encode().ljust(200)
    declared = headers | {"content-length": "201"}
    got, body, reads = drive(small_app, "POST", SESSION, declared, [exact + b" "])
    assert (got, body["code"], reads) == (413, "body_too_large", 0)
    # chunked: không có Content-Length, dừng đọc ngay khi vượt
    got, body, reads = drive(small_app, "POST", SESSION, headers, [exact[:150], b" " * 51, b" " * 500])
    assert (got, body["code"], reads) == (413, "body_too_large", 2)
    assert session_rows(db) == []
    got, body, reads = drive(small_app, "POST", SESSION, headers, [exact[:50], exact[50:]])
    assert (got, reads) == (200, 2)


def test_default_body_cap_is_one_mebibyte(client, owner):
    for size, status in ((1024 * 1024, 422), (1024 * 1024 + 1, 413)):
        response = client.post(SESSION, content=b" " * size, headers={"Origin": ORIGIN})
        assert response.status_code == status


def test_only_accepted_requests_refresh_idle_time(app, client, db, clock, owner, password):
    headers = signed_in(client, password)
    token = client.cookies[COOKIE]
    started = clock.now
    clock.advance(hours=1)
    assert client.delete(SESSION).status_code == 403
    assert client.delete(SESSION, headers={"Origin": ORIGIN}).status_code == 403
    actor = app.state.sessions.peek(token)
    assert actor is not None and actor.id == owner
    assert session_rows(db)[0].last_seen_at == started
    assert client.get(SESSION).status_code == 200
    assert session_rows(db)[0].last_seen_at == clock.now
    clock.advance(hours=1)
    app.add_api_route("/api/v1/bare", lambda: {}, methods=["POST"])
    assert client.post("/api/v1/bare", headers=write_headers(headers["x-csrf-token"])).status_code == 200
    assert session_rows(db)[0].last_seen_at == clock.now
    clock.advance(days=30)
    assert app.state.sessions.peek(token) is None


def test_api_responses_are_not_cached(app, client, owner, password):
    app.add_api_route(
        "/api/v1/cached", lambda: PlainTextResponse("ok", headers={"Cache-Control": "max-age=60"})
    )
    responses = [client.get(SESSION), client.get("/api/v1/nope"), login(client, password, None)]
    login_response = login(client, password)
    responses += [login_response, client.get(SESSION), client.get("/api/v1/nope")]
    responses.append(client.delete(SESSION, headers=write_headers(login_response.json()["csrfToken"])))
    for response in responses:
        assert response.headers.get_list("cache-control") == ["no-store"], response.url
    login(client, password)
    assert client.get("/api/v1/cached").headers.get_list("cache-control") == ["max-age=60"]
    assert "cache-control" not in client.get("/healthz").headers


def _wait_for_lock_wait(engine, other: threading.Thread) -> None:
    """Đợi tới khi phía còn lại xong hẳn hoặc đang chờ khóa."""
    waiting = text(
        "SELECT count(*) FROM pg_stat_activity "
        "WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    deadline = time.monotonic() + 10
    while other.is_alive():
        with engine.connect() as connection:
            if connection.scalar(waiting):
                return
        assert time.monotonic() < deadline, "the other side neither finished nor blocked"
        time.sleep(0.01)


def test_recover_waits_for_an_open_login_and_revokes_its_session(
    app, engine, db, password, tmp_path, monkeypatch
):
    from aegisflow.admin.owner import init_owner, recover_owner

    path = tmp_path / "recovery"
    init_owner(engine, path, lambda: password)
    store = app.state.sessions
    verified, release = threading.Event(), threading.Event()
    verify = store._verify

    def held(hashed, secret):
        result = verify(hashed, secret)
        verified.set()
        assert release.wait(10)
        return result

    monkeypatch.setattr(store, "_verify", held)
    results = []
    signing_in = threading.Thread(target=lambda: results.append(store.login(password, None)))
    recovering = threading.Thread(target=recover_owner, args=(engine, path, lambda: password + "-new"))
    signing_in.start()
    assert verified.wait(10)
    recovering.start()
    try:
        _wait_for_lock_wait(engine, recovering)
    finally:
        release.set()
        signing_in.join(10)
        recovering.join(10)
    [(token, _)] = results
    assert store.peek(token) is None


def test_login_waits_for_an_open_change_of_the_owner_row(app, engine, db, owner, password):
    """Riêng khóa hàng chủ: bên đổi mật khẩu giữ giao dịch mở mà không đụng login_throttle."""
    store = app.state.sessions
    results = []
    signing_in = threading.Thread(target=lambda: results.append(store.login(password, None)))
    with engine.begin() as connection:
        connection.execute(select(tables.owner_credential).with_for_update())
        connection.execute(
            update(tables.owner_credential).values(password_hash=store.hasher.hash(password + "-new"))
        )
        signing_in.start()
        _wait_for_lock_wait(engine, signing_in)
    signing_in.join(10)
    assert results == ["wrong"]
    assert session_rows(db) == []


def test_recover_clears_the_throttle_and_locks_it_before_the_owner(client, engine, db, password, tmp_path):
    from aegisflow.admin.owner import init_owner, recover_owner

    path = tmp_path / "recovery"
    init_owner(engine, path, lambda: password)
    for _ in range(5):
        login(client, "wrong-" + password)
    assert login(client, password).status_code == 429
    locks = []

    def record(conn, cursor, statement, *args):
        if "FOR UPDATE" in statement:
            locks.append("login_throttle" if "login_throttle" in statement else "owner_credential")

    event.listen(engine, "before_cursor_execute", record)
    try:
        recover_owner(engine, path, lambda: password + "-new")
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert locks == ["login_throttle", "owner_credential"]
    assert login(client, password + "-new").status_code == 200


def test_local_signin_requires_password_by_default(client, owner):
    response = client.post("/api/v1/session/local", headers={"Origin": ORIGIN, "X-YuCrew-Path": "direct"})
    assert_error(response, 403, "password_required")
