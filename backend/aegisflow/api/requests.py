"""Tạo request. Luật giống fixture của web (creation.ts, reducer.ts, fixture-client.ts)."""

import uuid
from functools import partial
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import Field
from sqlalchemy import Connection, Integer, cast, func, insert, select
from starlette.responses import Response

from aegisflow.api.commands import Blocked, CommandContext, Outcome, Recorded, command_context, run_command
from aegisflow.api.project_lock import lock_project
from aegisflow.api.security import require_project
from aegisflow.context import agent_pins
from aegisflow.context.agent_bundle import Bundle, LoadedVersion
from aegisflow.contracts.base import Contract, Flag
from aegisflow.contracts.entities import RequestStatus
from aegisflow.db.tables import repository_binding, request
from aegisflow.events import append_event, enqueue
from aegisflow.library import bindings
from aegisflow.orchestration.registry import Registry, RegistryError, RequestFlags

MAX_TITLE = 200
MAX_DESCRIPTION = 10_000
# String.prototype.trim() của JavaScript bỏ cả U+FEFF, str.strip() thì không.
BLANK = "".join(char for char in map(chr, range(0x3001)) if char.isspace()) + "\ufeff"

_Str = Annotated[str, Field(strict=True)]


class NewRequest(Contract):
    title: _Str
    description: _Str | None = None
    workflow: _Str
    touchesUi: Flag
    touchesBackend: Flag | None = None
    hasApprovedBaseline: Flag | None = None
    draft: Flag = False


def repository_reason(conn: Connection, project_id: str, draft: bool) -> str | None:
    binding = repository_binding.c
    row = conn.execute(
        select(binding.status, binding.clone_path, binding.permissions, binding.archived_at)
        .where(binding.project_id == project_id)
        .order_by(binding.archived_at.is_not(None))  # hàng còn sống trước hàng đã lưu trữ
        .limit(1)
        .with_for_update(read=True)
    ).first()
    if row and (row.archived_at or row.status in ("disabled", "archived")):
        return "repository_disabled"
    if draft:
        return None
    if row is None or not row.clone_path or row.status == "clone_failed":
        return "clone_required"
    if row.permissions.get("can_read") is not True:
        return "read_required"
    return None


def _next_key(conn: Connection, project_id: str) -> str:
    lock_project(conn, project_id)
    number = cast(func.substr(request.c.key, len("REQ-") + 1), Integer)
    last = conn.scalar(select(func.max(number)).where(request.c.project_id == project_id))
    return f"REQ-{(last or 0) + 1:03d}"


def insert_request(
    ctx: CommandContext,
    registry: Registry,
    body: NewRequest,
    conn: Connection,
    *,
    request_id: str | None = None,
    generated: bool = False,
    bundle: Bundle | None = None,
    prepared: LoadedVersion | None = None,
) -> Outcome:
    """Phần tạo dùng chung với follow_ups; request nháp không xếp hàng việc nào."""
    agent_pins.verify(conn, bundle, prepared)
    if prepared is not None:
        registry = prepared.registry
    workflow = registry.workflows.get(body.workflow)
    if workflow is not None and workflow.generated and not generated:
        return Blocked(("workflow_not_allowed",))
    reason = repository_reason(conn, ctx.project_id, body.draft)
    if reason:
        return Blocked((reason,))
    title = body.title.strip(BLANK)
    if not title or len(title) > MAX_TITLE or "\x00" in title:
        return Blocked(("invalid_title",))
    description = (body.description or "").strip(BLANK) or None
    if description and (len(description) > MAX_DESCRIPTION or "\x00" in description):
        return Blocked(("invalid_description",))
    flags = RequestFlags(
        touches_ui=body.touchesUi,
        touches_backend=not body.touchesUi if body.touchesBackend is None else body.touchesBackend,
        has_approved_baseline=bool(body.hasApprovedBaseline),
    )
    try:
        registry.resolve(body.workflow, flags)
    except RegistryError as error:
        return Blocked((error.code,))  # unknown_workflow, missing_ui_task

    assert registry.route_rules is not None
    request_id = request_id or uuid.uuid4().hex
    key = _next_key(conn, ctx.project_id)
    now = ctx.sessions.clock()
    conn.execute(
        insert(request).values(
            project_id=ctx.project_id,
            agent_version=prepared.version if prepared else None,
            library_binding=bindings.pin(conn, ctx.project_id, prepared),
            route_rule_version=registry.route_rules.version,
            route_rules=registry.route_rules.model_dump(mode="json"),
            id=request_id,
            key=key,
            title=title,
            description=description,
            workflow=body.workflow,
            **flags.model_dump(),
            draft=body.draft,
            status=RequestStatus.PLANNING,
            created_at=now,
            updated_at=now,
        )
    )
    if not body.draft:
        enqueue(
            conn,
            ctx.project_id,
            "request.submitted",
            f"request.submitted:{request_id}",
            {"request_id": request_id},
        )
    # Event luôn ghi sau cùng: khóa bộ đếm của project là khóa cuối.
    append_event(
        conn,
        ctx.project_id,
        "create",
        {"actor": ctx.actor.kind, "at": now.isoformat(), "requestId": request_id},
        actor_id=ctx.actor.id,
    )
    return Recorded({"key": key}, status=201)


router = APIRouter()


@router.post("/api/v1/projects/{project_id}/requests")
def create_request(
    body: NewRequest,
    http: Request,
    ctx: Annotated[CommandContext, Depends(command_context)],
) -> Response:
    with ctx.engine.connect() as conn:
        require_project(ctx.actor, ctx.project_id, conn)
    bundle = http.app.state.agent_bundle
    prepared = agent_pins.prepare(http.app.state.engine, bundle)
    handler = partial(insert_request, ctx, http.app.state.registry, body, bundle=bundle, prepared=prepared)
    return run_command(ctx, "create", "requests", body, handler)
