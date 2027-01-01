"""Lõi của mọi lệnh ghi: một giao dịch, chạy lại được bằng Idempotency-Key.

Thứ tự: phiên và quyền → khóa idempotency → precondition → luật nghiệp vụ (hai bước sau trong handler).
Chỉ Recorded và Pending được nhớ; Stale có cờ commit chỉ lưu revision phạm vi cổng.
"""

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import Connection, Engine, insert, select, text
from starlette.responses import JSONResponse, Response

from aegisflow.api.errors import ApiError
from aegisflow.api.security import require_actor, require_project, writer
from aegisflow.api.sessions import Actor, SessionStore
from aegisflow.contracts.base import Contract, canonical_json
from aegisflow.db.engine import etag_of
from aegisflow.db.tables import idempotency_record

_NAME = re.compile(r"[A-Za-z0-9_-]{1,100}")
# Khóa bigint hiện trong pg_locks thành hai nửa 32 bit, với objsubid = 1.
_LOCK_HELD = text(
    "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND granted AND objsubid = 1"
    " AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
    " AND classid::bigint = :high AND objid::bigint = :low)"
)


@dataclass(frozen=True)
class Recorded:
    value: dict[str, Any]
    status: int = 200


@dataclass(frozen=True)
class Pending:
    status_url: str


@dataclass(frozen=True)
class Conflict:
    code: str
    value: dict[str, Any] | None = None


@dataclass(frozen=True)
class Stale:
    current_revision: int
    reload_url: str | None = None  # None: snapshot của project
    commit: bool = False  # Chỉ chốt revision phạm vi cổng; không nhớ khóa idempotency.


@dataclass(frozen=True)
class PreconditionRequired:
    reload_url: str | None = None


@dataclass(frozen=True)
class Blocked:
    reasons: tuple[str, ...]
    request_keys: tuple[str, ...] = ()


Outcome = Recorded | Pending | Conflict | Stale | PreconditionRequired | Blocked


@dataclass(frozen=True)
class CommandContext:
    engine: Engine
    sessions: SessionStore
    token: str
    actor: Actor
    project_id: str
    idempotency_key: str
    if_match: str | None
    trace_id: str
    global_scope: bool = False


def command_context(
    project_id: str, request: Request, actor: Annotated[Actor, Depends(writer)]
) -> CommandContext:
    """Dependency của mọi route lệnh dưới /projects/{project_id}."""
    return CommandContext(
        engine=request.app.state.engine,
        sessions=request.app.state.sessions,
        token=request.state.token,
        actor=actor,
        project_id=project_id,
        idempotency_key=request.headers.get("idempotency-key", ""),
        if_match=request.headers.get("if-match"),
        trace_id=request.state.trace_id,
    )


def check_version(
    object_id: str, revision: int, *, if_match: str | None, seen_revision: int
) -> Stale | PreconditionRequired | None:
    """Precondition của lệnh sửa một đối tượng; `revision` đọc từ hàng đã khóa."""
    if not if_match:
        return PreconditionRequired()
    if seen_revision != revision or if_match != etag_of(object_id, revision):
        return Stale(revision)
    return None


def lock_key(actor_id: str, project_id: str, operation: str, key: str) -> int:
    """Khóa advisory 64 bit, giống nhau giữa mọi tiến trình."""
    digest = hashlib.sha256(canonical_json([actor_id, project_id, operation, key])).digest()
    return int.from_bytes(digest[:8], signed=True)


def _status_url(project_id: str, operation: str, key: str) -> str:
    return f"/api/v1/projects/{project_id}/commands/{operation}/{key}"


def _fingerprint(resource: str, body: Contract, if_match: str | None) -> str:
    content = {"resource": resource, "body": body.model_dump(mode="json"), "if_match": if_match}
    try:
        return hashlib.sha256(canonical_json(content)).hexdigest()
    except UnicodeEncodeError:  # JSON cho phép surrogate lẻ, UTF-8 và Postgres thì không
        raise ApiError(422, "invalid_request", "The request is not valid") from None


def _find(conn: Connection, actor_id: str, project_id: str, operation: str, key: str):
    record = idempotency_record.c
    query = select(record.fingerprint, record.status_code, record.response).where(
        record.actor_id == actor_id,
        record.project_id == project_id,
        record.operation == operation,
        record.key == key,
    )
    return conn.execute(query).first()


def _remember(
    conn: Connection, ctx: CommandContext, operation: str, fingerprint: str, status: int, body: dict
) -> None:
    conn.execute(
        insert(idempotency_record).values(
            actor_id=ctx.actor.id,
            project_id=ctx.project_id,
            operation=operation,
            key=ctx.idempotency_key,
            fingerprint=fingerprint,
            status_code=status,
            response=body,
        )
    )


def _render(ctx: CommandContext, outcome: Outcome) -> tuple[int, dict[str, Any]]:
    reload_url = (
        "/api/v1/budget-policy" if ctx.global_scope else f"/api/v1/projects/{ctx.project_id}/snapshot"
    )
    body: dict[str, Any]
    match outcome:
        case Recorded(value, status):
            return status, {"kind": "recorded", "value": value}
        case Pending(status_url):
            return 202, {"kind": "pending", "status_url": status_url}
        case Conflict(code):
            status, body = 409, {"kind": "conflict", "code": code}
            if outcome.value is not None:
                body["value"] = outcome.value
            message = "The command conflicts with an earlier one"
        case Stale():
            status, body = 412, {"kind": "stale", "code": "stale"}
            body["current_revision"] = outcome.current_revision
            body["reload_url"] = outcome.reload_url or reload_url
            message = "The data has changed, reload it"
        case PreconditionRequired():
            status, body = 428, {"kind": "precondition_required", "code": "precondition_required"}
            body["reload_url"] = outcome.reload_url or reload_url
            message = "Reload the data before changing it"
        case Blocked(reasons, request_keys):
            status, body = 422, {"kind": "blocked", "code": "blocked", "reasons": list(reasons)}
            if request_keys:
                body["requestKeys"] = list(request_keys)
            message = "The command is not allowed"
            if "empty_repository_use_feature" in reasons:
                message = "The repository has no code; use the feature workflow."
            elif "design_skip_requires_code" in reasons:
                message = "System design cannot be skipped when the repository has no code."
    return status, body | {"message": message, "trace_id": ctx.trace_id}


def _json(status: int, body: object) -> JSONResponse:
    return JSONResponse(body, status_code=status)


def run_command(
    ctx: CommandContext,
    operation: str,
    resource: str,
    body: Contract,
    handler: Callable[[Connection], Outcome],
    *,
    replay: Callable[[Connection], Outcome | None] | None = None,
) -> Response:
    """Chạy handler nhiều nhất một lần cho mỗi (actor, project, operation, Idempotency-Key).

    Mọi thứ handler ghi qua `conn`, gồm event và outbox, commit cùng bản ghi idempotency.
    Handler không commit, không gọi mạng và không đọc file.

    202 `pending` kèm status_url nghĩa là khóa đang chạy. status_url trả 404 nghĩa là "chưa biết":
    gửi lại lệnh với cùng khóa. 404 không bao giờ là "đã thất bại, hãy dùng khóa mới".

    Lệnh toàn cục không có project nên không có bản ghi idempotency: `replay` đọc lại kết quả của
    cùng khóa từ hàng mà handler đã ghi, và lệnh trùng đứng chờ thay vì nhận 202.
    """
    key = ctx.idempotency_key
    with ctx.engine.connect() as conn, conn.begin() as transaction:
        # Phiên có thể vừa bị thu hồi sau khi Guard cho qua: khóa hàng phiên trước mọi khóa hàng khác.
        if not ctx.sessions.hold(conn, ctx.token):
            raise ApiError(401, "unauthorized", "Sign in to continue")
        if not ctx.global_scope:
            require_project(ctx.actor, ctx.project_id, conn)
        if ctx.actor.kind != "owner":
            raise (
                ApiError(404, "not_found", "Not found")
                if (ctx.global_scope or operation == "budget-policy")
                else ApiError(403, "owner_required", "Only the owner can do this")
            )
        if not _NAME.fullmatch(key):
            raise ApiError(422, "invalid_idempotency_key", "Idempotency-Key is missing or not valid")
        fingerprint = _fingerprint(resource, body, ctx.if_match)
        lock = lock_key(ctx.actor.id, ctx.project_id, operation, key)
        if replay is not None:
            conn.execute(text("SELECT pg_advisory_xact_lock(:lock)"), {"lock": lock})
            outcome = replay(conn) or handler(conn)
            if not isinstance(outcome, Recorded) and not (isinstance(outcome, Stale) and outcome.commit):
                transaction.rollback()
            return _json(*_render(ctx, outcome))
        if not conn.scalar(text("SELECT pg_try_advisory_xact_lock(:lock)"), {"lock": lock}):
            return _json(*_render(ctx, Pending(_status_url(ctx.project_id, operation, key))))
        stored = _find(conn, ctx.actor.id, ctx.project_id, operation, key)
        if stored:
            if stored.fingerprint != fingerprint:
                return _json(*_render(ctx, Conflict("idempotency_conflict")))
            return _json(stored.status_code, stored.response)
        outcome = handler(conn)
        status, payload = _render(ctx, outcome)
        if isinstance(outcome, Recorded | Pending):
            _remember(conn, ctx, operation, fingerprint, status, payload)
        elif not (isinstance(outcome, Stale) and outcome.commit):
            transaction.rollback()
    return _json(status, payload)


router = APIRouter()


@router.get("/api/v1/projects/{project_id}/commands/{operation}/{key}")
def command_status(
    project_id: str,
    operation: str,
    key: str,
    request: Request,
    actor: Annotated[Actor, Depends(require_actor)],
) -> Response:
    """Kết quả đã lưu của một lệnh. Chỉ đọc: không chạy lệnh và không lấy khóa.

    404 nghĩa là "chưa biết" (lệnh có thể chưa tới): client gửi lại với cùng Idempotency-Key.
    Không được coi là "đã thất bại" rồi dùng khóa mới, vì lệnh có thể chạy hai lần.
    """
    with request.app.state.engine.connect() as conn:
        require_project(actor, project_id, conn)
        if _NAME.fullmatch(operation) and _NAME.fullmatch(key):
            lock = lock_key(actor.id, project_id, operation, key) % 2**64
            # Xem khóa trước rồi mới đọc: khóa chỉ nhả sau khi kết quả đã commit.
            held = conn.scalar(_LOCK_HELD, {"high": lock >> 32, "low": lock % 2**32})
            stored = _find(conn, actor.id, project_id, operation, key)
            if stored:
                return _json(stored.status_code, stored.response)
            if held:
                return _json(202, {"kind": "pending", "status_url": _status_url(project_id, operation, key)})
    raise ApiError(404, "not_found", "Not found")
