import asyncio
import logging
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import uvicorn
from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from aegisflow.runtime.preview import Previews, PreviewScope, preview_app


def test_preview_grant_is_single_use_and_scoped(tmp_path: Path) -> None:
    now = datetime(2026, 12, 24, tzinfo=UTC)
    previews = Previews(still_allowed=lambda scope: True, clock=lambda: now)
    scope = PreviewScope(
        project_id="p", request_id="r", attempt_id="a", snapshot_digest="s", fixture_digest="f"
    )
    a = previews.allocate(scope, 60, tmp_path / "a.sock")
    b = previews.allocate(scope, 60, tmp_path / "b.sock")
    with TestClient(preview_app(previews), base_url=b.origin) as client:
        assert client.get("/__aegisflow/open", params={"token": a.token}).status_code == 403
        assert (
            client.get("/__aegisflow/open", params={"token": b.token}, follow_redirects=False).status_code
            == 303
        )
        assert client.get("/__aegisflow/open", params={"token": b.token}).status_code == 403
        previews.revoke(b.id)
        assert client.get("/").status_code == 403
    with TestClient(preview_app(previews), base_url=a.origin) as client:
        assert (
            client.get("/__aegisflow/open", params={"token": a.token}, follow_redirects=False).status_code
            == 303
        )
        previews.revoke_request("r")
        assert client.get("/").status_code == 403


def test_preview_expiration_and_unknown_host(tmp_path: Path) -> None:
    now = [datetime(2026, 12, 24, tzinfo=UTC)]
    previews = Previews(still_allowed=lambda scope: True, clock=lambda: now[0])
    scope = PreviewScope(
        project_id="p", request_id="r", attempt_id="a", snapshot_digest="s", fixture_digest="f"
    )
    lease = previews.allocate(scope, 1, tmp_path / "upstream.sock")
    with TestClient(preview_app(previews), base_url=lease.origin) as client:
        assert client.get("/", headers={"host": "unknown.localhost"}).status_code == 404
        now[0] += timedelta(seconds=1)
        assert client.get("/__aegisflow/open", params={"token": lease.token}).status_code == 403


def test_certificates_only_for_open_previews(tmp_path: Path) -> None:
    now = [datetime(2026, 12, 24, tzinfo=UTC)]
    previews = Previews(still_allowed=lambda scope: True, clock=lambda: now[0])
    scope = PreviewScope(
        project_id="p", request_id="r", attempt_id="a", snapshot_digest="s", fixture_digest="f"
    )
    lease = previews.allocate(scope, 60, tmp_path / "upstream.sock")
    name = f"pv-{lease.id}.localhost"
    with TestClient(preview_app(previews), base_url="http://127.0.0.1:8102") as client:

        def ask(domain: str) -> int:
            return client.get("/__aegisflow/tls", params={"domain": domain}).status_code

        assert ask(name) == 200
        for other in ("", lease.id, "pv-aaaaaaaaaaaaaaaa.localhost", "console.yucrew.localhost"):
            assert ask(other) == 403
        assert (
            client.get("/__aegisflow/tls", headers={"host": name}, params={"domain": name}).status_code == 403
        )
        now[0] += timedelta(seconds=61)
        assert ask(name) == 403


def test_caddy_preview_site_is_separate() -> None:
    config = (Path(__file__).resolve().parents[3] / "deploy/Caddyfile").read_text()
    assert "*.localhost:{$YUCREW_PREVIEW_HTTPS_PORT:8444}" in config
    assert "127.0.0.1:{$YUCREW_PREVIEW_PORT:8102}" in config
    assert "header_regexp Host" in config
    assert "on_demand" in config and "/__aegisflow/tls" in config


def test_open_redirect_security_headers(tmp_path: Path) -> None:
    now = datetime(2026, 12, 24, tzinfo=UTC)
    previews = Previews(still_allowed=lambda scope: True, clock=lambda: now)
    scope = PreviewScope(
        project_id="p", request_id="r", attempt_id="a", snapshot_digest="s", fixture_digest="f"
    )
    lease = previews.allocate(scope, 60, tmp_path / "upstream.sock")
    with TestClient(preview_app(previews), base_url=lease.origin) as client:
        response = client.get("/__aegisflow/open", params={"token": lease.token}, follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["referrer-policy"] == "no-referrer"
        cookie = response.headers["set-cookie"].lower()
        assert all(part in cookie for part in ("; secure", "; httponly", "; path=/", "samesite=lax"))
        assert "domain" not in cookie


def test_forward_headers_over_unix_socket(tmp_path: Path) -> None:
    received = {}

    async def upstream(request):
        received.update(request.headers)
        response = Response(await request.body())
        response.raw_headers.extend(
            [
                (b"set-cookie", b"one=1; Path=/"),
                (b"set-cookie", b"two=2; Path=/"),
                (b"set-cookie", b"blocked=1; Domain =localhost"),
                (b"set-cookie", b"__Host-aegisflow=1; Path=/"),
                (b"set-cookie", b"__Host-af_preview=1; Path=/"),
                (b"strict-transport-security", b"max-age=1"),
            ]
        )
        return response

    path = tmp_path / "up.sock"
    server = uvicorn.Server(
        uvicorn.Config(
            Starlette(routes=[Route("/", upstream, methods=["POST"])]), uds=str(path), log_level="critical"
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 5
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.01)
        assert server.started
        now = datetime(2026, 12, 24, tzinfo=UTC)
        previews = Previews(still_allowed=lambda scope: True, clock=lambda: now)
        scope = PreviewScope(
            project_id="p", request_id="r", attempt_id="a", snapshot_digest="s", fixture_digest="f"
        )
        lease = previews.allocate(scope, 60, path)
        with TestClient(preview_app(previews), base_url=lease.origin) as client:
            client.get("/__aegisflow/open", params={"token": lease.token}, follow_redirects=False)
            session = client.cookies.get("__Host-af_preview")
            assert session is not None
            response = client.post(
                "/",
                content=b"body",
                headers={
                    "authorization": "private",
                    "x-forwarded-for": "private",
                    "cookie": "__Host-af_preview=" + session + "; __Host-aegisflow=private; keep=yes",
                },
            )
            assert response.status_code == 200
            assert response.content == b"body"
            assert "authorization" not in received and "x-forwarded-for" not in received
            assert received["cookie"] == "keep=yes"
            assert response.headers.get_list("set-cookie") == ["one=1; Path=/", "two=2; Path=/"]
            assert "strict-transport-security" not in response.headers
            assert response.headers["x-content-type-options"] == "nosniff"
    finally:
        server.should_exit = True
        thread.join(5)
        assert not thread.is_alive()


def _scope() -> PreviewScope:
    return PreviewScope(
        project_id="p", request_id="r", attempt_id="a", snapshot_digest="s", fixture_digest="f"
    )


def _start_upstream(path: Path, handler):
    server = uvicorn.Server(
        uvicorn.Config(
            Starlette(routes=[Route("/{path:path}", handler, methods=["GET", "POST"])]),
            uds=str(path),
            log_level="critical",
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.01)
    assert server.started
    return server, thread


def _open(client: TestClient, token: str) -> None:
    response = client.get("/__aegisflow/open", params={"token": token}, follow_redirects=False)
    assert response.status_code == 303


def test_forward_raw_path_query_and_get_has_no_transfer_encoding(tmp_path: Path) -> None:
    received: dict[str, object] = {}

    async def upstream(request):
        received["raw_path"] = request.scope["raw_path"]
        received["query_string"] = request.scope["query_string"]
        received["transfer_encoding"] = request.headers.get("transfer-encoding")
        received["body"] = await request.body()
        return JSONResponse({"ok": True})

    socket = tmp_path / "upstream.sock"
    server, thread = _start_upstream(socket, upstream)
    try:
        previews = Previews(still_allowed=lambda scope: True, clock=lambda: datetime.now(UTC))
        lease = previews.allocate(_scope(), 60, socket)
        with TestClient(preview_app(previews), base_url=lease.origin) as client:
            _open(client, lease.token)
            response = client.get("/a%2Fb?x=%20")
            assert response.status_code == 200
            assert received["raw_path"] == b"/a%2Fb"
            assert received["query_string"] == b"x=%20"
            assert received["transfer_encoding"] is None
            assert received["body"] == b""
    finally:
        server.should_exit = True
        thread.join(5)
        assert not thread.is_alive()


def test_oversized_content_length_is_rejected_before_upstream(tmp_path: Path) -> None:
    seen = 0

    async def upstream(request):
        nonlocal seen
        seen += 1
        return Response("unexpected")

    socket = tmp_path / "upstream.sock"
    server, thread = _start_upstream(socket, upstream)
    try:
        previews = Previews(still_allowed=lambda scope: True, clock=lambda: datetime.now(UTC))
        lease = previews.allocate(_scope(), 60, socket)
        with TestClient(preview_app(previews), base_url=lease.origin) as client:
            _open(client, lease.token)
            response = client.post("/", content=b"x", headers={"content-length": str(10 * 1024 * 1024 + 1)})
            assert response.status_code == 413
            assert seen == 0
    finally:
        server.should_exit = True
        thread.join(5)
        assert not thread.is_alive()


def test_chunked_upload_is_capped(tmp_path: Path) -> None:
    received = 0

    async def upstream(request):
        nonlocal received
        received = len(await request.body())
        return Response("unexpected")

    socket = tmp_path / "upstream.sock"
    server, thread = _start_upstream(socket, upstream)
    try:
        previews = Previews(still_allowed=lambda scope: True, clock=lambda: datetime.now(UTC))
        lease = previews.allocate(_scope(), 60, socket)

        def chunks():
            for _ in range(11):
                yield b"x" * 1024 * 1024

        with TestClient(preview_app(previews), base_url=lease.origin) as client:
            _open(client, lease.token)
            response = client.post("/", content=chunks())
            assert response.status_code == 413
            assert received <= 10 * 1024 * 1024
    finally:
        server.should_exit = True
        thread.join(5)
        assert not thread.is_alive()


def test_missing_socket_is_generic_502(tmp_path: Path) -> None:
    previews = Previews(still_allowed=lambda scope: True, clock=lambda: datetime.now(UTC))
    lease = previews.allocate(_scope(), 60, tmp_path / "missing.sock")
    with TestClient(preview_app(previews), base_url=lease.origin) as client:
        _open(client, lease.token)
        response = client.get("/secret-path")
        assert response.status_code == 502
        assert response.text == "Bad gateway"
        assert "/secret-path" not in response.text


def test_expired_revocations_are_pruned(tmp_path: Path) -> None:
    now = [datetime(2026, 12, 24, tzinfo=UTC)]
    previews = Previews(still_allowed=lambda scope: True, clock=lambda: now[0])
    lease = previews.allocate(_scope(), 60, tmp_path / "missing.sock")
    previews.revoke(lease.id)
    assert lease.id in previews.revoked
    now[0] += timedelta(hours=1, minutes=1, seconds=1)
    previews.allocate(_scope(), 60, tmp_path / "other.sock")
    assert lease.id not in previews.revoked


def test_preview_does_not_log_token_or_cookie(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    previews = Previews(still_allowed=lambda scope: True, clock=lambda: datetime.now(UTC))
    lease = previews.allocate(_scope(), 60, tmp_path / "missing.sock")
    with TestClient(preview_app(previews), base_url=lease.origin) as client:
        client.get("/__aegisflow/open", params={"token": lease.token}, follow_redirects=False)
        session = client.cookies.get("__Host-af_preview")
        assert session is not None
        caplog.clear()
        with caplog.at_level(logging.DEBUG):
            client.get("/")
    assert lease.token not in caplog.text
    assert session not in caplog.text


@pytest.fixture
def gateway(tmp_path: Path):
    """Cổng preview trên TCP thật, upstream trên Unix socket thật."""
    running = []

    def start(handler, still_allowed=lambda scope: True):
        path = tmp_path / "live.sock"
        running.append(_start_upstream(path, handler))
        previews = Previews(still_allowed=still_allowed, clock=lambda: datetime.now(UTC))
        server = uvicorn.Server(
            uvicorn.Config(preview_app(previews), host="127.0.0.1", port=0, log_level="critical")
        )
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        running.append((server, thread))
        deadline = time.monotonic() + 5
        while not server.started:
            assert time.monotonic() < deadline
            time.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]

        def session(attempt="a"):
            lease = previews.allocate(_scope().model_copy(update={"attempt_id": attempt}), 60, path)
            host = {"host": lease.origin.removeprefix("https://")}
            opened = httpx.get(
                f"http://127.0.0.1:{port}/__aegisflow/open", params={"token": lease.token}, headers=host
            )
            assert opened.status_code == 303
            cookie = opened.headers["set-cookie"].split(";")[0]
            client = httpx.Client(
                base_url=f"http://127.0.0.1:{port}", headers={**host, "cookie": cookie}, timeout=5
            )
            return lease, client

        return previews, session

    yield start
    for server, thread in reversed(running):
        server.force_exit = server.should_exit = True
        thread.join(5)
        assert not thread.is_alive()


@pytest.mark.parametrize("late_piece", [True, False])
def test_pieces_arrive_one_by_one_until_revoked(gateway, late_piece: bool) -> None:
    release = [threading.Event(), threading.Event()]

    async def upstream(request):
        async def pieces():
            yield b"first"
            for event, piece in zip(release, (b"second", b"later"), strict=True):
                while not event.is_set():
                    await asyncio.sleep(0.01)
                yield piece

        return StreamingResponse(pieces(), media_type="text/plain")

    previews, session = gateway(upstream)
    lease, client = session()
    with client, client.stream("GET", "/") as response:
        chunks = response.iter_raw()
        assert next(chunks) == b"first"
        release[0].set()
        assert next(chunks) == b"second"
        time.sleep(0.1)  # cổng đang chờ mảnh thứ ba
        previews.revoke(lease.id)
        if late_piece:
            release[1].set()
        started = time.monotonic()
        assert list(chunks) == []
        assert time.monotonic() - started < 3


def test_lost_permission_closes_requests_and_open_streams(gateway) -> None:
    state = {"mode": "yes"}

    def still_allowed(scope: PreviewScope) -> bool:
        if state["mode"] == "raise":
            raise RuntimeError("authorization probe failed")
        return state["mode"] == "yes"

    async def upstream(request):
        async def silent():
            yield b"first"
            await asyncio.sleep(30)

        return StreamingResponse(silent()) if request.url.path == "/stream" else Response("ok")

    _, session = gateway(upstream, still_allowed)
    _, client = session()
    with client:
        assert client.get("/").text == "ok"
        for mode in ("no", "raise"):
            state["mode"] = mode
            assert client.get("/").status_code == 403
        state["mode"] = "yes"
        with client.stream("GET", "/stream") as response:
            chunks = response.iter_raw()
            assert next(chunks) == b"first"
            state["mode"] = "no"
            assert list(chunks) == []


def test_slow_permission_check_does_not_delay_other_previews(gateway) -> None:
    slow, blocked, unblock = threading.Event(), threading.Event(), threading.Event()

    def still_allowed(scope: PreviewScope) -> bool:
        if scope.attempt_id == "a" and slow.is_set():
            blocked.set()
            assert unblock.wait(5)
        return True

    async def upstream(request):
        return Response("ok")

    _, session = gateway(upstream, still_allowed)
    (_, first), (_, second) = session("a"), session("b")
    slow.set()
    statuses: list[int] = []
    thread = threading.Thread(target=lambda: statuses.append(first.get("/").status_code))
    thread.start()
    try:
        assert blocked.wait(5)
        assert second.get("/").text == "ok"
        assert statuses == []
    finally:
        unblock.set()
        thread.join(5)
        first.close()
        second.close()
    assert statuses == [200]


def test_expired_previews_are_forgotten(tmp_path: Path) -> None:
    now = [datetime(2026, 12, 24, tzinfo=UTC)]
    previews = Previews(still_allowed=lambda scope: True, clock=lambda: now[0])
    previews.allocate(_scope(), 60, tmp_path / "a.sock")
    now[0] += timedelta(hours=1, minutes=2)
    lease = previews.allocate(_scope(), 60, tmp_path / "b.sock")
    assert set(previews.entries) == {lease.id}


def test_websocket_handshake_is_refused(tmp_path: Path) -> None:
    previews = Previews(still_allowed=lambda scope: True, clock=lambda: datetime.now(UTC))
    lease = previews.allocate(_scope(), 60, tmp_path / "missing.sock")
    with TestClient(preview_app(previews), base_url=lease.origin) as client:
        with pytest.raises(WebSocketDisconnect) as error:
            with client.websocket_connect("/"):
                pass
        assert error.value.code == 1008


def test_upstream_closing_in_headers_is_generic_502(tmp_path: Path) -> None:
    import socket

    path = tmp_path / "broken.sock"
    ready = threading.Event()

    def upstream() -> None:
        listener = socket.socket(socket.AF_UNIX)
        listener.bind(str(path))
        listener.listen(1)
        ready.set()
        connection, _ = listener.accept()
        connection.recv(4096)
        connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 1\r\n")
        connection.close()
        listener.close()

    thread = threading.Thread(target=upstream)
    thread.start()
    assert ready.wait(5)
    previews = Previews(still_allowed=lambda scope: True, clock=lambda: datetime.now(UTC))
    lease = previews.allocate(_scope(), 60, path)
    with TestClient(preview_app(previews), base_url=lease.origin) as client:
        _open(client, lease.token)
        response = client.get("/private-path")
        assert response.status_code == 502
        assert response.text == "Bad gateway"
        assert "private-path" not in response.text
    thread.join(5)
    assert not thread.is_alive()


def test_register_external_digest_is_single_use_and_cannot_replace(tmp_path):
    import hashlib
    import secrets

    now = datetime(2026, 12, 24, tzinfo=UTC)
    previews = Previews(still_allowed=lambda _: True, clock=lambda: now)
    scope = PreviewScope(
        project_id="p", request_id="r", attempt_id="g", snapshot_digest="s", fixture_digest="f"
    )
    token = secrets.token_urlsafe(32)
    identifier = "a" * 16
    previews.register(
        identifier,
        scope,
        now + timedelta(minutes=30),
        tmp_path / "app.sock",
        hashlib.sha256(token.encode()).hexdigest(),
    )
    host = f"pv-{identifier}.localhost"
    assert previews.check(host, token, opening=True)[0] == 200
    with pytest.raises(ValueError):
        previews.register(
            identifier,
            scope,
            now + timedelta(minutes=30),
            tmp_path / "app.sock",
            hashlib.sha256(token.encode()).hexdigest(),
        )
    assert previews.check(host, token, opening=True)[0] == 403
    previews.revoke(identifier)
    with pytest.raises(ValueError):
        previews.register(
            identifier,
            scope,
            now + timedelta(minutes=30),
            tmp_path / "app.sock",
            hashlib.sha256(token.encode()).hexdigest(),
        )
