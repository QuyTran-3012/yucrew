"""API hàng đợi quản lý hệ thống; Docker chỉ do ops sử dụng."""

import asyncio
import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BeforeValidator
from sqlalchemy import and_, insert, select, text
from starlette.concurrency import run_in_threadpool

from aegisflow.api.budget_policy import _context
from aegisflow.api.commands import Conflict, Recorded, _fingerprint, lock_key, run_command
from aegisflow.api.errors import ApiError
from aegisflow.api.security import writer
from aegisflow.api.sessions import Actor
from aegisflow.api.system_contracts import (
    AgentBox,
    SystemCleanupList,
    SystemCleanupRequest,
    SystemCommandReceipt,
    SystemCommandRequest,
    SystemCommandStatus,
    SystemLogs,
    SystemView,
)
from aegisflow.api.system_logs import mask_system_logs
from aegisflow.contracts.base import Contract, canonical_json
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.ops import store
from aegisflow.ops.services import SERVICES, ServiceId

router = APIRouter()
BASE = "/api/v1/system"
WAIT_SECONDS = 8.0


def owner(actor: Annotated[Actor, Depends(writer)]) -> Actor:
    if actor.kind != "owner":
        raise ApiError(403, "owner_required", "Only the owner can do this")
    return actor


Owner = Annotated[Actor, Depends(owner)]


class SystemEmpty(Contract):
    pass


class SystemListInput(Contract):
    lines: int | None = None


def _boxes(conn):
    s, r, task, a, ra, acc = t.stage_run, t.request, t.task, t.attempt, t.runtime_attempt, t.runtime_account
    source = s.join(r, and_(s.c.project_id == r.c.project_id, s.c.request_id == r.c.id))
    source = source.outerjoin(task, and_(task.c.project_id == s.c.project_id, task.c.id == s.c.task_id))
    source = source.outerjoin(
        a, and_(a.c.project_id == s.c.project_id, a.c.stage_run_id == s.c.id, a.c.ended_at.is_(None))
    )
    source = source.outerjoin(ra, and_(ra.c.project_id == a.c.project_id, ra.c.attempt_id == a.c.id))
    source = source.outerjoin(acc, acc.c.id == ra.c.account_id)
    rows = conn.execute(
        select(
            s.c.id,
            s.c.request_id,
            r.c.key,
            s.c.project_id,
            s.c.stage_id,
            task.c.key.label("task_key"),
            acc.c.label,
            a.c.model,
            a.c.started_at,
            s.c.queued_at,
        )
        .select_from(source)
        .where(s.c.status == "running")
    ).all()
    return tuple(
        AgentBox(
            run_id=x.id,
            request_id=x.request_id,
            request_key=x.key,
            project_id=x.project_id,
            stage_id=x.stage_id,
            task_key=x.task_key,
            account_label=x.label,
            model=x.model,
            since=x.started_at or x.queued_at,
        )
        for x in rows
    )


def _view(conn):
    row = conn.execute(select(t.system_status)).mappings().one_or_none()
    boxes = _boxes(conn)
    report = row["report"] if row else {}
    checked = row["checked_at"] if row else None
    stale = checked is None or datetime.now(UTC) - checked > timedelta(seconds=60)
    install = report.get("install", {"kind": "host", "canManage": False})
    pending = {
        r.service: r
        for r in conn.execute(
            select(t.system_command).where(
                t.system_command.c.service.is_not(None),
                t.system_command.c.action.in_(("restart", "stop", "start")),
                t.system_command.c.state.in_(("waiting", "running")),
            )
        )
    }
    by_id = {item["id"]: item for item in report.get("services", [])} if install["kind"] == "compose" else {}
    if install["kind"] == "host":
        install = {"kind": "host", "canManage": False}
    services = []
    for service in SERVICES:
        item = {
            "id": service,
            "state": "missing",
            "since": None,
            "restarts": None,
            "image": None,
            "version": None,
            "cpuPercent": None,
            "memoryBytes": None,
            "lastExit": None,
            **by_id.get(service, {}),
        }
        state = item["state"]
        actions = []
        if install.get("canManage") and state != "missing":
            actions = ["logs"]
            if service != "database":
                actions.append("restart")
            if service in ("worker", "timer", "preview"):
                if state == "running":
                    actions.append("stop")
                if state in ("stopped", "failed"):
                    actions.append("start")
        p = pending.get(service)
        item.update(
            actions=actions,
            pending={
                "id": p.id,
                "action": p.action,
                "state": p.state,
                "waitsFor": len(boxes) if service == "worker" and p.mode == "wait" else 0,
            }
            if p
            else None,
        )
        services.append(item)
    revision = row["revision"] if row else 0
    return SystemView.model_validate(
        {
            "checkedAt": checked,
            "stale": stale,
            "install": install,
            "services": services,
            "boxes": boxes,
            "boxLimit": 3,
            "storage": report.get("storage"),
            "tools": report.get(
                "tools",
                [
                    {"id": x, "version": None, "state": "missing"}
                    for x in ("codex", "claude", "gitleaks", "semgrep", "browser")
                ],
            ),
            "revision": revision,
            "etag": etag_of("system", revision),
        }
    )


@router.get(BASE, response_model=SystemView)
def system_view(http: Request, response: Response, actor: Owner):
    with http.app.state.engine.connect() as conn:
        view = _view(conn)
    response.headers["ETag"] = view.etag
    return view


def _ask(http, actor, action, service, mode, body, require_match=False):
    ctx = _context(None, http, actor)
    resource = f"{action}:{service}"
    fingerprint = _fingerprint(resource, body, ctx.if_match)
    key = hashlib.sha256(canonical_json([actor.id, ctx.idempotency_key])).hexdigest()

    def replay(conn):
        detail = conn.scalar(
            select(t.audit_log.c.detail)
            .where(
                t.audit_log.c.action == "system.command", t.audit_log.c.detail["command_key"].astext == key
            )
            .limit(1)
        )
        if detail is None:
            return None
        return (
            Recorded(detail["response"])
            if detail["fingerprint"] == fingerprint
            else Conflict("idempotency_conflict")
        )

    def execute(conn):
        conn.execute(
            text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_key("system", "", "system", "all")}
        )
        view = _view(conn)
        if not view.install.can_manage:
            return Conflict("not_supported")
        if view.stale:
            raise ApiError(503, "manager_offline", "System manager is offline")
        if require_match:
            if not ctx.if_match:
                raise ApiError(428, "precondition_required", "If-Match is required")
            if ctx.if_match != view.etag:
                return Conflict("stale_revision")
        if service and action in ("restart", "stop", "start"):
            entry = next(x for x in view.services if x.id == service)
            if entry.pending:
                return Conflict("already_running")
            if action not in entry.actions:
                return Conflict("not_supported")
        if (
            service
            and action == "logs"
            and "logs" not in next(x for x in view.services if x.id == service).actions
        ):
            return Conflict("not_supported")
        command_id = str(uuid.uuid4())
        store.ask(
            conn,
            command_id,
            action,
            service,
            mode,
            body.model_dump(mode="json"),
            key,
            actor.id,
            datetime.now(UTC),
        )
        result = {"commandId": command_id}
        conn.execute(
            insert(t.audit_log).values(
                actor_id=actor.id,
                action="system.command",
                detail={
                    "action": action,
                    "service": service,
                    "command_key": key,
                    "fingerprint": fingerprint,
                    "response": result,
                },
            )
        )
        return Recorded(result)

    result = run_command(ctx, "system", resource, body, execute, replay=replay)
    payload = json.loads(bytes(result.body))
    if result.status_code != 200:
        raise ApiError(result.status_code, payload.get("code", "not_supported"), "System command failed")
    return payload["value"]


@router.post(BASE + "/check", response_model=SystemCommandReceipt)
def check(http: Request, actor: Owner):
    return _ask(http, actor, "check", None, None, SystemEmpty())


@router.post(BASE + "/services/{service}/{action}", response_model=SystemCommandReceipt)
def service_command(
    service: ServiceId,
    action: Literal["restart", "stop", "start"],
    body: SystemCommandRequest,
    http: Request,
    actor: Owner,
):
    return _ask(http, actor, action, service, body.mode, body, True)


@router.post(BASE + "/cleanup", response_model=SystemCommandReceipt)
def cleanup(body: SystemCleanupRequest, http: Request, actor: Owner):
    return _ask(http, actor, "cleanup", None, None, body)


def _read_command(engine, command_id):
    with engine.connect() as conn:
        return (
            conn.execute(select(t.system_command).where(t.system_command.c.id == command_id))
            .mappings()
            .one_or_none()
        )


@router.get(BASE + "/commands/{command_id}", response_model=SystemCommandStatus)
def command_status(command_id: str, http: Request, actor: Owner):
    row = _read_command(http.app.state.engine, command_id)
    if row is None:
        raise ApiError(404, "not_found", "Not found")
    return {"state": row["state"], "code": row["code"]}


async def _list(http, actor, action, service, body):
    # GET không có khóa từ client; mỗi lần đọc là một lệnh mới.
    http.scope["headers"] = [(k, v) for k, v in http.scope["headers"] if k.lower() != b"idempotency-key"] + [
        (b"idempotency-key", uuid.uuid4().hex.encode())
    ]
    if hasattr(http, "_headers"):
        del http._headers
    receipt = await run_in_threadpool(_ask, http, actor, action, service, None, body)
    deadline = asyncio.get_running_loop().time() + WAIT_SECONDS
    while asyncio.get_running_loop().time() < deadline:
        remaining = deadline - asyncio.get_running_loop().time()
        try:
            row = await asyncio.wait_for(
                run_in_threadpool(_read_command, http.app.state.engine, receipt["commandId"]), remaining
            )
        except TimeoutError:
            break
        if row and row["state"] == "done":
            return row["output"]
        if row and row["state"] in ("failed", "expired"):
            raise ApiError(503, row["code"] or "docker_error", "System command failed")
        await asyncio.sleep(min(0.2, max(0, deadline - asyncio.get_running_loop().time())))
    raise ApiError(503, "manager_offline", "System manager is offline")


@router.get(BASE + "/services/{service}/logs", response_model=SystemLogs)
async def logs(
    service: ServiceId,
    http: Request,
    actor: Owner,
    lines: Annotated[Literal[200, 500, 1000], BeforeValidator(int)] = 200,
):
    output = await _list(http, actor, "logs", service, SystemListInput(lines=lines))
    source = output.get("lines", [])
    clean = []
    used = 0
    cut = bool(output.get("cut")) or len(source) > 1000
    for item in source[:1000]:
        parts, truncated = mask_system_logs(item["text"].encode("utf-8", "replace"))
        value = " ".join(parts)
        available = 512 * 1024 - used
        encoded = value.encode()
        if len(encoded) > available:
            value = encoded[:available].decode("utf-8", "ignore")
            truncated = True
        clean.append({"at": item.get("at"), "stream": item["stream"], "text": value})
        used += len(value.encode())
        cut = cut or truncated
        if used >= 512 * 1024:
            cut = cut or len(clean) < len(source)
            break
    return {"lines": clean, "cut": cut}


@router.get(BASE + "/cleanup", response_model=SystemCleanupList)
async def cleanup_list(http: Request, actor: Owner):
    return await _list(http, actor, "cleanup_list", None, SystemEmpty())
