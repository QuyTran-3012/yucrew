"""Lệnh preview chỉ ghi lease; API không có Docker."""

import hashlib
import json
import secrets
import string
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import Field
from sqlalchemy import Connection, func, insert, select, text, update
from starlette.responses import JSONResponse

from aegisflow.api.commands import (
    Blocked,
    CommandContext,
    Recorded,
    check_version,
    command_context,
    run_command,
)
from aegisflow.api.decisions import lock_row, missing
from aegisflow.api.security import require_actor, require_project
from aegisflow.api.sessions import Actor
from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.design.errors import DesignRejected
from aegisflow.design.origins import OPEN, preview_target, still_allowed
from aegisflow.design.ui_config import load_ui

ROOT = Path(__file__).resolve().parents[3]
router = APIRouter(prefix="/api/v1/projects/{project_id}/requests/{request_id}/previews")


class Empty(Contract):
    pass


class OpenedPreview(Contract):
    id: str
    origin: str
    token: str | None = Field(repr=False)
    expiresAt: datetime


class PreviewCommand(Contract):
    kind: Literal["recorded"]
    value: OpenedPreview


class CurrentPreview(Contract):
    id: str | None = None
    status: Literal["requested", "building", "ready", "closed", "failed"] | None
    reason: str | None
    expiresAt: datetime | None
    mode: Literal["route", "storybook", "static_html"] | None


def installation_lock(conn: Connection, install_id: str) -> None:
    key = int.from_bytes(hashlib.sha256(("preview:" + install_id).encode()).digest()[:8], signed=True)
    conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})


def request_preview(conn: Connection, project: str, request: str, *, install_id: str) -> OpenedPreview:
    """Giới hạn toàn bản cài dưới khóa chung, rồi mới khóa request."""
    installation_lock(conn, install_id)
    lock_row(conn, t.request, project, id=request)
    now = conn.execute(select(func.clock_timestamp())).scalar_one()
    target = preview_target(conn, project, request)
    if isinstance(target, str):
        raise DesignRejected(target)
    opened = conn.execute(
        select(t.preview).where(
            t.preview.c.project_id == project,
            t.preview.c.gate_run_id == target.gate_run_id,
            t.preview.c.status.in_(OPEN),
        )
    ).first()
    if opened is not None:
        if still_allowed(conn, opened, now=now):
            return OpenedPreview(
                id=opened.id,
                origin=f"https://pv-{opened.id}.localhost:8444",
                token=None,
                expiresAt=opened.expires_at,
            )
        # Chờ tiến trình riêng dọn app trước khi lấy chỗ cho lease khác.
        raise DesignRejected("preview_closing")
    count = conn.execute(
        select(func.count())
        .select_from(t.preview)
        .where(t.preview.c.install_id == install_id, t.preview.c.status.in_(OPEN))
    ).scalar_one()
    if count >= 2:
        raise DesignRejected("preview_limit")
    identifier = "".join(secrets.choice(string.ascii_lowercase + string.digits) for _ in range(16))
    token = secrets.token_urlsafe(32)
    expires = now + timedelta(minutes=30)
    conn.execute(
        insert(t.preview).values(
            **target.model_dump(),
            id=identifier,
            install_id=install_id,
            token_digest=hashlib.sha256(token.encode()).hexdigest(),
            status="requested",
            created_at=now,
            expires_at=expires,
        )
    )
    return OpenedPreview(
        id=identifier, origin=f"https://pv-{identifier}.localhost:8444", token=token, expiresAt=expires
    )


def _enabled(http: Request, conn=None) -> bool:
    from aegisflow.effective_settings import effective, for_request

    if conn is None:
        settings = for_request(http)
        return settings.previews == "on" and settings.execution != "simulated"
    settings = effective(conn, http.app.state.settings)
    return settings.previews == "on" and settings.execution != "simulated"


def _ui_enabled(http: Request, binding: str | None) -> bool:
    try:
        return _enabled(http) and binding is not None and load_ui(ROOT, binding) is not None
    except DesignRejected:
        return False


@router.post("", response_model=PreviewCommand)
def open_preview(
    request_id: str, http: Request, ctx: Annotated[CommandContext, Depends(command_context)]
) -> Response:
    # Đọc cấu hình ngoài giao dịch lệnh, không đọc cây ứng viên trong API.
    with ctx.engine.connect() as conn:
        require_project(ctx.actor, ctx.project_id, conn)
        lock_row(conn, t.request, ctx.project_id, id=request_id)
        binding = conn.scalar(
            select(t.repository_binding.c.id).where(
                t.repository_binding.c.project_id == ctx.project_id,
                t.repository_binding.c.archived_at.is_(None),
            )
        )
    enabled = _ui_enabled(http, binding)
    issued = None

    def handler(conn):
        nonlocal issued
        from aegisflow.api.commands import lock_key

        conn.execute(
            text("SELECT pg_advisory_xact_lock_shared(:lock)"),
            {"lock": lock_key("settings", "", "setting", "previews")},
        )
        if not enabled or not _enabled(http, conn):
            return Blocked(("preview_disabled",))
        try:
            issued = request_preview(
                conn, ctx.project_id, request_id, install_id=http.app.state.settings.preview_install_id
            )
        except DesignRejected as exc:
            return Blocked((exc.code,))
        # Chỉ bản trả HTTP đầu tiên nhận token; idempotency lưu null.
        return Recorded(issued.model_copy(update={"token": None}).model_dump(mode="json"))

    response = run_command(ctx, "preview-open", f"requests/{request_id}/previews", Empty(), handler)
    if issued is not None and issued.token is not None and response.status_code == 200:
        payload = json.loads(bytes(response.body))
        payload["value"]["token"] = issued.token
        return JSONResponse(payload)
    return response


@router.get("/current", response_model=CurrentPreview)
def current_preview(
    project_id: str,
    request_id: str,
    http: Request,
    response: Response,
    actor: Annotated[Actor, Depends(require_actor)],
) -> dict:
    with http.app.state.engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
        require_project(actor, project_id, conn)
        if actor.kind != "owner":
            raise missing()
        if not conn.scalar(
            select(t.request.c.id).where(t.request.c.project_id == project_id, t.request.c.id == request_id)
        ):
            raise missing()
        row = conn.execute(
            select(t.preview)
            .where(t.preview.c.project_id == project_id, t.preview.c.request_id == request_id)
            .order_by(t.preview.c.created_at.desc(), t.preview.c.id.desc())
            .limit(1)
        ).first()
        binding = conn.scalar(
            select(t.repository_binding.c.id).where(
                t.repository_binding.c.project_id == project_id, t.repository_binding.c.archived_at.is_(None)
            )
        )
        enabled = _ui_enabled(http, binding)
        if row is None:
            return {
                "status": None,
                "reason": "preview_disabled" if not enabled else "no_preview",
                "expiresAt": None,
                "mode": None,
            }
        response.headers["ETag"] = etag_of(row.id, 1)
        allowed = still_allowed(conn, row) if row.status in OPEN else False
        return {
            "id": row.id,
            "status": row.status,
            "reason": (row.reason if row.status not in OPEN or allowed else "not_allowed")
            if enabled
            else "preview_disabled",
            "expiresAt": row.expires_at,
            "mode": row.mode,
        }


@router.delete("/{preview_id}")
def close_preview(
    request_id: str, preview_id: str, ctx: Annotated[CommandContext, Depends(command_context)]
) -> Response:
    def handler(conn):
        lock_row(conn, t.request, ctx.project_id, id=request_id)
        row = lock_row(conn, t.preview, ctx.project_id, id=preview_id, request_id=request_id)
        failed = check_version(row.id, 1, if_match=ctx.if_match, seen_revision=1)
        if failed:
            return failed
        if row.status in OPEN:
            conn.execute(
                update(t.preview)
                .where(t.preview.c.id == row.id)
                .values(status="closed", reason="owner_closed", closed_at=func.clock_timestamp())
            )
        return Recorded({"id": row.id, "status": "closed"})

    return run_command(ctx, "preview-close", f"requests/{request_id}/previews/{preview_id}", Empty(), handler)
