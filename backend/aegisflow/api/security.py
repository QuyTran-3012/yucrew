"""Chặn trước mọi route: trace_id, Host, phiên, Origin, CSRF, giới hạn body.

Mọi kiểm tra chạy trong middleware, trước khi body được đọc.
"""

import hmac
import logging
import re
import uuid
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import Depends, Request
from sqlalchemy import Connection, select
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders
from starlette.requests import HTTPConnection
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from aegisflow.api.errors import ApiError, error_response
from aegisflow.api.sessions import COOKIE, Actor, SessionStore, csrf_token
from aegisflow.db.tables import project_member

# Route không cần phiên. Mọi thứ khác, kể cả đường dẫn không tồn tại, trả 401.
PUBLIC_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        ("POST", "/api/v1/session"),
        ("GET", "/api/v1/session"),
        ("GET", "/healthz"),
        ("POST", "/api/v1/session/local"),
        ("GET", "/api/v1/session/local"),
    }
)
_LOGIN = ("POST", "/api/v1/session")
_SAFE_METHODS = ("GET", "HEAD")
MAX_BODY_BYTES = 1024 * 1024
_HOST = re.compile(r"(\[[0-9a-f:.]+\]|[a-z0-9.-]+)(:[0-9]{1,5})?")
_log = logging.getLogger("aegisflow.api")


def _hostname(host: str) -> str | None:
    matched = _HOST.fullmatch(host.lower())
    return matched[1] if matched else None


class Guard:
    """Middleware ASGI thuần, để luồng SSE sau này không bị đệm."""

    def __init__(
        self, app: ASGIApp, *, console_origin: str, sessions: SessionStore, max_body_bytes: int
    ) -> None:
        self.app = app
        self.sessions = sessions
        self.console_origin = console_origin
        self.hostname = _hostname(urlsplit(console_origin).netloc)
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] != "http":
            return await send({"type": "websocket.close", "code": 1008})

        trace_id = uuid.uuid4().hex
        state = scope.setdefault("state", {})
        state["trace_id"] = trace_id
        started = False
        is_api = f"{scope['path']}/".startswith("/api/")

        async def tracked(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                if is_api:
                    message.setdefault("headers", [])
                    MutableHeaders(scope=message).setdefault("cache-control", "no-store")
            await send(message)

        try:
            await self._admit(scope, state)
            body = await self._capped(scope, receive)
            if body is not None:
                await self.app(scope, body, tracked)
        except Exception as error:
            if isinstance(error, ApiError):
                failure = error
            else:
                # Chỉ ghi tên lớp lỗi: nội dung và traceback có thể chứa dữ liệu gửi lên.
                _log.error("unhandled error trace_id=%s type=%s", trace_id, type(error).__name__)
                failure = ApiError(500, "internal_error", "Unexpected error")
            if not started:
                await error_response(failure, trace_id)(scope, receive, tracked)

    async def _admit(self, scope: Scope, state: dict) -> None:
        """Host → phiên → Origin → CSRF. Chỉ request qua hết mới được tính lại thời gian rảnh."""
        connection = HTTPConnection(scope)
        route = (scope["method"], scope["path"])
        local_post = route == ("POST", "/api/v1/session/local")
        hosts = connection.headers.getlist("host")
        if len(hosts) != 1 or _hostname(hosts[0]) != self.hostname:
            if local_post:
                raise ApiError(403, "password_required", "Password required")
            raise ApiError(400, "invalid_host", "Unknown host")
        token = connection.cookies.get(COOKIE)
        actor = None
        if token and route != ("GET", "/healthz"):
            actor = await run_in_threadpool(self.sessions.peek, token)
        if actor is None and route not in PUBLIC_ROUTES:
            raise _unauthorized()
        if scope["method"] not in _SAFE_METHODS:
            if connection.headers.getlist("origin") != [self.console_origin]:
                if local_post:
                    raise ApiError(403, "password_required", "Password required")
                raise ApiError(403, "invalid_origin", "Origin is not allowed")
            if route != _LOGIN and not local_post:
                # Ngoài đăng nhập, lệnh ghi nào tới đây cũng đã có phiên.
                presented = connection.headers.get("x-csrf-token", "").encode("latin-1")
                if not token or not hmac.compare_digest(presented, csrf_token(token).encode()):
                    raise ApiError(403, "invalid_csrf", "CSRF token is missing or wrong")
        if token and actor:
            actor = await run_in_threadpool(self.sessions.use, token)
            if actor:
                state["actor"], state["token"] = actor, token
            elif route not in PUBLIC_ROUTES:  # vừa bị thu hồi giữa hai bước
                raise _unauthorized()

    async def _capped(self, scope: Scope, receive: Receive) -> Receive | None:
        """Đọc trọn body trong giới hạn rồi phát lại cho app. None nếu client đã ngắt.

        Đếm ở đây chứ không trong receive của app, vì FastAPI đổi mọi lỗi lúc đọc body thành 400.
        """
        too_large = ApiError(413, "body_too_large", "Request body is too large")
        declared = HTTPConnection(scope).headers.get("content-length", "")
        if declared.isascii() and declared.isdigit() and int(declared) > self.max_body_bytes:
            raise too_large
        body = bytearray()
        more = True
        while more:
            message = await receive()
            if message["type"] != "http.request":
                return None
            body += message.get("body", b"")
            if len(body) > self.max_body_bytes:
                raise too_large
            more = message.get("more_body", False)
        pending: list[Message] = [{"type": "http.request", "body": bytes(body), "more_body": False}]

        async def replay() -> Message:
            return pending.pop() if pending else await receive()

        return replay


def _unauthorized() -> ApiError:
    return ApiError(401, "unauthorized", "Sign in to continue")


def require_actor(request: Request) -> Actor:
    actor = getattr(request.state, "actor", None)
    if actor is None:
        raise _unauthorized()
    return actor


def writer(actor: Annotated[Actor, Depends(require_actor)]) -> Actor:
    """Actor của một lệnh ghi. Origin và CSRF đã kiểm trong Guard, trước khi đọc body.

    Mọi route ghi (trừ đăng nhập) phải phụ thuộc vào hàm này.
    """
    return actor


def require_project(actor: Actor, project_id: str, conn: Connection) -> None:
    member = select(project_member.c.project_id).where(
        project_member.c.project_id == project_id, project_member.c.actor_id == actor.id
    )
    # Postgres không nhận NUL trong text: id như vậy không thể tồn tại.
    if "\x00" in project_id or conn.execute(member).first() is None:
        # Project của người khác và project không tồn tại phải giống hệt nhau.
        raise ApiError(404, "not_found", "Not found")
