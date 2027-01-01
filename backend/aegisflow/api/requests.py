"""Tạo request. Luật giống fixture của web (creation.ts, reducer.ts, fixture-client.ts)."""

import uuid
from functools import partial
from pathlib import Path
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
from aegisflow.context.source_tree import SourceRejected, SourceTree
from aegisflow.contracts.base import Contract, Flag
from aegisflow.contracts.entities import RequestStatus
from aegisflow.db.tables import repository_binding, request
from aegisflow.events import append_event, enqueue
from aegisflow.execution.current_state import Ceiling
from aegisflow.library import bindings
from aegisflow.orchestration.design_scope import known_has_code, refusal
from aegisflow.orchestration.registry import (
    DesignChoice,
    Registry,
    RegistryError,
    RequestFlags,
    has_system_design,
)
from aegisflow.quality.current_state import CurrentStateError, documents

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
    designChoice: DesignChoice = "auto"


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
    data_dir: Path | None = None,
    current_state: bool = False,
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
    binding = conn.execute(
        select(
            repository_binding.c.clone_path,
            repository_binding.c.remote_sha,
            repository_binding.c.status,
            repository_binding.c.permissions,
        ).where(repository_binding.c.project_id == ctx.project_id, repository_binding.c.archived_at.is_(None))
    ).first()
    code_present = (
        known_has_code(binding.clone_path, binding.remote_sha, data_dir)
        if binding and binding.status == "ready" and binding.permissions.get("can_read") is True
        else None
    )
    denied = refusal(body.workflow, body.designChoice, code_present, generated=generated)
    if denied:
        return Blocked((denied,))
    ceiling = None
    if current_state:
        if binding is None or binding.status != "ready" or not binding.remote_sha or not data_dir:
            return Blocked(("repository_base_unreadable",))
        clone = Path(binding.clone_path)
        if not clone.is_absolute():
            clone = (data_dir / clone).resolve()
            if not clone.is_relative_to(data_dir.resolve()):
                return Blocked(("repository_base_unreadable",))
        try:
            targets = documents(tuple(entry.path for entry in SourceTree(clone, binding.remote_sha).paths()))
            if targets.code:
                return Blocked((targets.code,))
            ceiling = Ceiling(base_sha=binding.remote_sha, targets=targets)
        except (SourceRejected, CurrentStateError, ValueError, OSError):
            return Blocked(("repository_base_unreadable",))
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
        design_choice=body.designChoice,
        design=None,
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
            current_state_ceiling=ceiling.model_dump(mode="json") if ceiling else None,
            base_sha=ceiling.base_sha if ceiling else None,
            workflow=body.workflow,
            touches_ui=flags.touches_ui,
            touches_backend=flags.touches_backend,
            has_approved_baseline=flags.has_approved_baseline,
            design_choice=flags.design_choice,
            design_scope=flags.design
            if has_system_design(registry, body.workflow, flags.design_choice)
            else None,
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


class RecordCurrentState(Contract):
    pass


@router.post("/api/v1/projects/{project_id}/requests/current-state")
def record_current_state(
    body: RecordCurrentState,
    http: Request,
    ctx: Annotated[CommandContext, Depends(command_context)],
) -> Response:
    with ctx.engine.connect() as conn:
        require_project(ctx.actor, ctx.project_id, conn)
    bundle = http.app.state.agent_bundle
    prepared = agent_pins.prepare(http.app.state.engine, bundle)
    request_body = NewRequest(
        title="Ghi hiện trạng repository",
        description=(
            "Ghi phần tài liệu hiện trạng còn thiếu tại docs/architecture/current-state.md và "
            "docs/design-system.md. Giữ nguyên tài liệu tương đương đã có và dẫn tới chúng. "
            "Mỗi nhận định dẫn file và dòng tại commit gốc theo [path:line@commit]. "
            "Nếu cùng việc có nhiều cách làm, liệt kê các file và đề xuất một cách; không sửa mã. "
            "Trần ghi do máy chủ đặt; kế hoạch không được nới quyền."
        ),
        workflow="small-change",
        touchesUi=False,
        touchesBackend=False,
        designChoice="skip",
    )
    handler = partial(
        insert_request,
        ctx,
        http.app.state.registry,
        request_body,
        bundle=bundle,
        prepared=prepared,
        data_dir=http.app.state.settings.data_dir,
        current_state=True,
    )
    return run_command(ctx, "create", "requests/current-state", body, handler)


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
    handler = partial(
        insert_request,
        ctx,
        http.app.state.registry,
        body,
        bundle=bundle,
        prepared=prepared,
        data_dir=http.app.state.settings.data_dir,
    )
    return run_command(ctx, "create", "requests", body, handler)
