"""Tạo project, binding và request scaffold từ bằng chứng bootstrap đã xác nhận."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Body, Depends, Request, Response
from pydantic import Field
from sqlalchemy import Connection, insert, select, update

from aegisflow.admin.owner import create_project_rows
from aegisflow.api.bootstrap import owner
from aegisflow.api.budget_policy import _context
from aegisflow.api.commands import (
    Blocked,
    CommandContext,
    Conflict,
    Recorded,
    command_context,
    run_command,
)
from aegisflow.api.decisions import missing
from aegisflow.api.repositories import NewRepository, _register
from aegisflow.api.requests import MAX_TITLE, NewRequest, insert_request, repository_reason
from aegisflow.api.security import require_project, writer
from aegisflow.api.sessions import Actor
from aegisflow.context import agent_pins
from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t
from aegisflow.orchestration.registry import DesignChoice

router = APIRouter()


class BootstrapProjectBody(Contract):
    name: Annotated[str, Field(max_length=200, pattern=r"^[^\x00]*[^\s\x00][^\x00]*$")]


class BootstrapRepositoryBody(Contract):
    profileRef: str


@router.post("/api/v1/bootstrap/intents/{intent_id}/project")
def project(
    intent_id: str,
    body: BootstrapProjectBody,
    request: Request,
    actor: Annotated[Actor, Depends(writer)],
) -> Response:
    owner(actor)
    if "\x00" in intent_id:
        raise missing()
    ctx = _context(None, request, actor)

    def replay(conn: Connection):
        saved = conn.execute(
            select(t.bootstrap_link, t.project.c.name)
            .join(t.project, t.project.c.id == t.bootstrap_link.c.project_id)
            .where(
                t.bootstrap_link.c.actor_id == actor.id,
                t.bootstrap_link.c.command_key == ctx.idempotency_key,
            )
        ).first()
        if saved is None:
            return None
        if saved.intent_id != intent_id or saved.name != body.name.strip():
            return Conflict("idempotency_conflict")
        return Recorded({"projectId": saved.project_id})

    def handle(conn: Connection):
        saved = conn.execute(
            select(t.bootstrap_intent).where(t.bootstrap_intent.c.id == intent_id).with_for_update()
        ).first()
        if saved is None:
            raise missing()
        if saved.status != "done":
            return Blocked(("bootstrap_not_done",))
        if conn.scalar(
            select(t.bootstrap_link.c.project_id).where(t.bootstrap_link.c.intent_id == intent_id)
        ):
            return Blocked(("already_linked",))
        project_id = create_project_rows(conn, body.name.strip(), actor.id)
        conn.execute(
            insert(t.bootstrap_link).values(
                intent_id=intent_id,
                project_id=project_id,
                actor_id=actor.id,
                command_key=ctx.idempotency_key,
            )
        )
        return Recorded({"projectId": project_id})

    return run_command(ctx, "bootstrap-project", intent_id, body, handle, replay=replay)


@router.post("/api/v1/projects/{project_id}/bootstrap/repository")
def repository(
    body: BootstrapRepositoryBody, ctx: Annotated[CommandContext, Depends(command_context)]
) -> Response:
    def handle(conn: Connection):
        intent_id = conn.scalar(
            select(t.bootstrap_link.c.intent_id).where(t.bootstrap_link.c.project_id == ctx.project_id)
        )
        if intent_id is None:
            return Blocked(("not_bootstrapped",))
        receipt = conn.scalar(
            select(t.bootstrap_operation.c.receipt).where(
                t.bootstrap_operation.c.intent_id == intent_id,
                t.bootstrap_operation.c.kind == "create_repository",
                t.bootstrap_operation.c.status == "confirmed",
            )
        )
        if receipt is None:
            return Blocked(("bootstrap_not_done",))
        return _register(
            ctx,
            NewRepository(
                url=f"https://github.com/{receipt['full_name']}",
                defaultBranch=receipt["default_branch"],
                profileRef=body.profileRef,
            ),
            False,
            conn,
            expected_id=receipt["repository_id"],
        )

    return run_command(ctx, "bootstrap-repository", "bootstrap", body, handle)


class ScaffoldBody(Contract):
    designChoice: DesignChoice = "skip"


_DEFAULT_SCAFFOLD_BODY = ScaffoldBody()


@router.post("/api/v1/projects/{project_id}/bootstrap/scaffold")
def scaffold(
    http: Request,
    ctx: Annotated[CommandContext, Depends(command_context)],
    body: Annotated[ScaffoldBody, Body()] = _DEFAULT_SCAFFOLD_BODY,
) -> Response:
    """Mở request sinh mã đầu tiên. Mỗi project chỉ một lần, kể cả khi request đó bị hủy."""
    with ctx.engine.connect() as conn:
        require_project(ctx.actor, ctx.project_id, conn)
    bundle = http.app.state.agent_bundle
    prepared = agent_pins.prepare(http.app.state.engine, bundle)
    registry = prepared.registry if prepared else http.app.state.registry

    def handle(conn: Connection):
        # Khóa binding trước, rồi liên kết, rồi mới tới project và request.
        unready = repository_reason(conn, ctx.project_id, False)
        link = conn.execute(
            select(t.bootstrap_link).where(t.bootstrap_link.c.project_id == ctx.project_id).with_for_update()
        ).first()
        if link is None:
            return Blocked(("not_bootstrapped",))
        if link.request_id is not None:
            return Blocked(("already_started",))
        binding = conn.execute(
            select(t.repository_binding.c.status, t.repository_binding.c.remote_sha).where(
                t.repository_binding.c.project_id == ctx.project_id,
                t.repository_binding.c.archived_at.is_(None),
            )
        ).first()
        if unready or binding is None or binding.status != "ready" or binding.remote_sha is None:
            return Blocked(("repository_not_ready",))
        receipt = conn.scalar(
            select(t.bootstrap_operation.c.receipt).where(
                t.bootstrap_operation.c.intent_id == link.intent_id,
                t.bootstrap_operation.c.kind == "create_seed",
                t.bootstrap_operation.c.status == "confirmed",
            )
        )
        if receipt is None or receipt.get("commit_sha") != binding.remote_sha:
            return Blocked(("base_moved",))
        name = conn.scalar(select(t.project.c.name).where(t.project.c.id == ctx.project_id)) or ""
        request_id = uuid.uuid4().hex
        request_body = NewRequest(
            title=("Scaffold: " + " ".join(name.split()))[:MAX_TITLE],
            workflow="scaffold" if body.designChoice == "skip" else "scaffold-design",
            designChoice="auto" if body.designChoice == "skip" else body.designChoice,
            touchesUi=False,
            touchesBackend=False,
        )
        outcome = insert_request(
            ctx,
            registry,
            request_body,
            conn,
            request_id=request_id,
            generated=True,
            bundle=bundle,
            prepared=prepared,
        )
        if not isinstance(outcome, Recorded):
            return outcome
        conn.execute(
            update(t.bootstrap_link)
            .where(t.bootstrap_link.c.intent_id == link.intent_id)
            .values(request_id=request_id)
        )
        return Recorded(outcome.value | {"requestId": request_id}, status=outcome.status)

    return run_command(ctx, "bootstrap-scaffold", "bootstrap", body, handle)
