"""Lease preview và cổng truy cập riêng.

Tiến trình chạy cổng này phải tắt access log: token mở nằm trong query.
"""

import asyncio
import hashlib
import re
import secrets
import string
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

import httpx
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect, Request
from starlette.responses import PlainTextResponse, RedirectResponse, StreamingResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket

from aegisflow.api.sessions import COOKIE
from aegisflow.contracts.base import Contract


class PreviewScope(Contract):
    project_id: str
    request_id: str
    attempt_id: str
    snapshot_digest: str
    fixture_digest: str


class PreviewLease(Contract):
    id: str
    scope: PreviewScope
    origin: str
    token: str
    expires_at: datetime


class Previews:
    def __init__(
        self,
        origin_port: int = 8444,
        *,
        still_allowed: Callable[[PreviewScope], bool],
        clock: Callable[[], datetime],
    ):
        self.origin_port = origin_port
        self.still_allowed = still_allowed
        self.clock = clock
        self.lock = threading.RLock()
        self.revoked: dict[str, datetime] = {}
        self.entries: dict[str, tuple[PreviewScope, datetime, Path, bytes | None, bytes | None]] = {}

    def register(
        self,
        identifier: str,
        scope: PreviewScope,
        expires_at: datetime,
        upstream_socket: Path,
        token_digest: str,
    ) -> None:
        """Nhận lease bền; không cho nạp lại token đã dùng hoặc đã thu hồi."""
        if not re.fullmatch(r"[a-z0-9]{16}", identifier) or not re.fullmatch(r"[a-f0-9]{64}", token_digest):
            raise ValueError("Invalid preview grant")
        with self.lock:
            self._prune()
            if identifier in self.entries or identifier in self.revoked or expires_at <= self.clock():
                raise ValueError("Invalid preview grant")
            self.entries[identifier] = (scope, expires_at, upstream_socket, bytes.fromhex(token_digest), None)

    def allocate(self, scope: PreviewScope, ttl_s: int, upstream_socket: Path) -> PreviewLease:
        if not 1 <= ttl_s <= 3600:
            raise ValueError("Invalid TTL")
        with self.lock:
            self._prune()
            alphabet = string.ascii_lowercase + string.digits
            identifier = "".join(secrets.choice(alphabet) for _ in range(16))
            while identifier in self.entries or identifier in self.revoked:
                identifier = "".join(secrets.choice(alphabet) for _ in range(16))
            token = secrets.token_urlsafe(32)
            expires = self.clock() + timedelta(seconds=ttl_s)
            self.entries[identifier] = (scope, expires, upstream_socket, self._digest(token), None)
            return PreviewLease(
                id=identifier,
                scope=scope,
                origin=f"https://pv-{identifier}.localhost:{self.origin_port}",
                token=token,
                expires_at=expires,
            )

    @staticmethod
    def _digest(value: str) -> bytes:
        return hashlib.sha256(value.encode()).digest()

    def _prune(self) -> None:
        now = self.clock()
        self.revoked = {
            key: expiry for key, expiry in self.revoked.items() if expiry + timedelta(hours=1) > now
        }
        self.entries = {
            key: entry for key, entry in self.entries.items() if entry[1] + timedelta(hours=1) > now
        }

    def live(self, host: str) -> bool:
        """Còn hạn và chưa bị thu hồi; không hỏi database."""
        with self.lock:
            identifier = host.removeprefix("pv-").removesuffix(".localhost")
            entry = self.entries.get(identifier)
            return entry is not None and host == f"pv-{identifier}.localhost" and entry[1] > self.clock()

    def revoke(self, identifier: str) -> None:
        with self.lock:
            if identifier in self.entries:
                entry = self.entries.pop(identifier)
                self.revoked[identifier] = entry[1]

    def revoke_request(self, request_id: str) -> None:
        with self.lock:
            for identifier, entry in tuple(self.entries.items()):
                if entry[0].request_id == request_id:
                    del self.entries[identifier]
                    self.revoked[identifier] = entry[1]

    def check(self, host: str, value: str, *, opening: bool) -> tuple[int, Path | str | None]:
        identifier = host.removeprefix("pv-").removesuffix(".localhost")
        if host != f"pv-{identifier}.localhost":
            return 404, None
        with self.lock:
            self._prune()
            entry = self.entries.get(identifier)
            if entry is None:
                return (403 if identifier in self.revoked else 404), None
        try:
            allowed = self.still_allowed(entry[0])
        except Exception:
            allowed = False
        with self.lock:
            if self.entries.get(identifier) != entry or not allowed or entry[1] <= self.clock():
                return 403, None
            expected = entry[3] if opening else entry[4]
            if expected is None or not secrets.compare_digest(expected, self._digest(value)):
                return 403, None
            if opening:
                new_session = secrets.token_urlsafe(32)
                self.entries[identifier] = (*entry[:3], None, self._digest(new_session))
                return 200, new_session
            return 200, entry[2]


HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}
PREVIEW_COOKIE = "__Host-af_preview"
HEADER_TIMEOUT_S = 60
RECHECK_S = 1.0
SECURITY = {
    "referrer-policy": "no-referrer",
    "x-content-type-options": "nosniff",
    "cross-origin-opener-policy": "same-origin",
}


def filtered(headers, *, response: bool = False):
    connection = set()
    for name, value in headers:
        if name.lower() == b"connection":
            connection.update(item.strip().lower() for item in value.split(b","))
    result = []
    for name, value in headers:
        key = name.decode("latin-1").lower()
        if key in HOP or name.lower() in connection:
            continue
        if response:
            if key in {"strict-transport-security", "service-worker-allowed", *SECURITY}:
                continue
            if key == "set-cookie":
                parts = value.decode("latin-1").split(";")
                cookie_name = parts[0].split("=", 1)[0].strip()
                if cookie_name in {COOKIE, PREVIEW_COOKIE} or any(
                    p.split("=", 1)[0].strip().lower() == "domain" for p in parts[1:]
                ):
                    continue
        else:
            if key in {"authorization", "forwarded", "x-real-ip", "host", "content-length"} or key.startswith(
                "x-forwarded-"
            ):
                continue
            if key == "cookie":
                cookies = [
                    p.strip()
                    for p in value.decode("latin-1").split(";")
                    if p.strip().split("=", 1)[0] not in {COOKIE, PREVIEW_COOKIE}
                ]
                if not cookies:
                    continue
                value = "; ".join(cookies).encode("latin-1")
        result.append((name, value))
    return result


class BodyTooLarge(Exception):
    pass


def preview_app(previews: Previews) -> Starlette:
    async def handle(request: Request):
        opening = request.url.path == "/__aegisflow/open" and request.method == "GET"
        value = request.query_params.get("token", "") if opening else request.cookies.get(PREVIEW_COOKIE, "")
        host = request.url.hostname or ""
        if host == "127.0.0.1" and request.url.path == "/__aegisflow/tls":
            # Caddy hỏi trước khi cấp chứng chỉ: chỉ tên của preview đang mở.
            known = previews.live(request.query_params.get("domain", ""))
            return PlainTextResponse("", status_code=200 if known else 403)
        status, result = await run_in_threadpool(previews.check, host, value, opening=opening)
        if status != 200:
            return PlainTextResponse(
                "Not found" if status == 404 else "Forbidden",
                status_code=status,
                headers={"Cache-Control": "no-store"},
            )
        if opening:
            assert isinstance(result, str)
            response = RedirectResponse(
                "/", status_code=303, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
            )
            # Người dùng đi từ origin của console sang, nên Chrome không gửi cookie Strict.
            # Lax vẫn chặn POST, iframe và fetch từ trang khác.
            response.set_cookie(PREVIEW_COOKIE, result, secure=True, httponly=True, samesite="lax", path="/")
            return response
        if request.headers.get("upgrade", "").lower() == "websocket":
            return PlainTextResponse("Forbidden", status_code=403, headers={"Cache-Control": "no-store"})
        assert isinstance(result, Path)

        content_length = request.headers.get("content-length")
        transfer_encoding = request.headers.get("transfer-encoding")
        try:
            declared_length = int(content_length) if content_length is not None else None
        except ValueError:
            return PlainTextResponse("Bad request", status_code=400, headers={"Cache-Control": "no-store"})
        if declared_length is not None and declared_length > 10 * 1024 * 1024:
            return PlainTextResponse("Request too large", status_code=413)

        async def body():
            size = 0
            async for chunk in request.stream():
                size += len(chunk)
                if size > 10 * 1024 * 1024:
                    raise BodyTooLarge()
                yield chunk

        client = httpx.AsyncClient(
            transport=httpx.AsyncHTTPTransport(uds=str(result), retries=0),
            trust_env=False,
            timeout=httpx.Timeout(5.0, read=None),
            follow_redirects=False,
        )
        raw_path = request.scope.get("raw_path")
        if not isinstance(raw_path, bytes):
            raw_path = request.url.path.encode("ascii")
        raw_query = request.scope.get("query_string", b"")
        if not isinstance(raw_query, bytes):
            raw_query = request.url.query.encode("ascii")
        if raw_query:
            raw_path += b"?" + raw_query
        url = httpx.URL("http://preview").copy_with(raw_path=raw_path)
        request_headers = filtered(request.headers.raw)
        if content_length is not None:
            request_headers.append((b"content-length", content_length.encode("ascii")))
        content = body() if content_length is not None or transfer_encoding is not None else None
        try:
            upstream = await asyncio.wait_for(
                client.send(
                    client.build_request(request.method, url, headers=request_headers, content=content),
                    stream=True,
                ),
                HEADER_TIMEOUT_S,
            )
        except BodyTooLarge:
            await client.aclose()
            return PlainTextResponse("Request too large", status_code=413)
        except (httpx.HTTPError, OSError, ClientDisconnect):
            await client.aclose()
            return PlainTextResponse("Bad gateway", status_code=502, headers={"Cache-Control": "no-store"})
        except BaseException:
            await client.aclose()
            raise

        async def stream():
            chunks = upstream.aiter_raw()
            pending: asyncio.Task[bytes | None] | None = None
            checked = time.monotonic()
            try:
                while True:
                    if pending is None:
                        pending = asyncio.ensure_future(anext(chunks, None))
                    # Luồng im lặng vẫn phải bị cắt khi quyền xem hết.
                    await asyncio.wait({pending}, timeout=RECHECK_S)
                    if time.monotonic() - checked >= RECHECK_S:
                        status, _ = await run_in_threadpool(previews.check, host, value, opening=False)
                        if status != 200:
                            break
                        checked = time.monotonic()
                    if not previews.live(host):
                        break
                    if pending.done():
                        chunk, pending = pending.result(), None
                        if chunk is None:
                            break
                        yield chunk
            except httpx.HTTPError:
                pass
            finally:
                if pending is not None:
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)
                await upstream.aclose()
                await client.aclose()

        response = StreamingResponse(stream(), status_code=upstream.status_code)
        response.raw_headers = filtered(upstream.headers.raw, response=True) + [
            (k.encode(), v.encode()) for k, v in SECURITY.items()
        ]
        return response

    async def websocket(websocket: WebSocket):
        await websocket.close(code=1008)

    return Starlette(
        routes=[
            WebSocketRoute("/{path:path}", websocket),
            Route(
                "/{path:path}", handle, methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
            ),
        ]
    )
