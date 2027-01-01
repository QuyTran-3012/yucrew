"""Đọc và đăng ký repository của project."""

import uuid
from functools import partial
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import Connection, Row, Table, insert, select
from sqlalchemy.exc import IntegrityError
from starlette.responses import Response

from aegisflow.api.commands import (
    Blocked,
    CommandContext,
    Conflict,
    Outcome,
    Recorded,
    command_context,
    run_command,
)
from aegisflow.api.decisions import missing
from aegisflow.api.github_token import router as github_token_router
from aegisflow.api.paging import page
from aegisflow.api.repository_actions import router as actions_router
from aegisflow.api.repository_rules import normalize_url, valid_branch
from aegisflow.api.security import require_actor, require_project
from aegisflow.api.sessions import Actor
from aegisflow.contracts.base import Contract
from aegisflow.db.engine import etag_of
from aegisflow.db.tables import project as project_table
from aegisflow.db.tables import project_member
from aegisflow.db.tables import repository_binding as binding
from aegisflow.db.tables import repository_operation as operation
from aegisflow.db.tables import repository_profile as profile
from aegisflow.db.tables import request as requests
from aegisflow.events import append_event, enqueue
from aegisflow.orchestration.code_graph import repository_state as graph_state


class NewRepository(Contract):
    url: str
    profileRef: str
    defaultBranch: str | None = None


def _register(
    ctx: CommandContext,
    body: NewRepository,
    check: bool,
    conn: Connection,
    *,
    expected_id: int | None = None,
) -> Outcome:
    url = normalize_url(body.url)
    if not url:
        return Blocked(("invalid_repository_url",))
    if "\x00" in body.profileRef:
        return Blocked(("profile_unavailable",))
    row = conn.execute(
        select(profile).where(profile.c.project_id == ctx.project_id, profile.c.ref == body.profileRef)
    ).first()
    if row is None:
        return Blocked(("profile_unavailable",))
    branch = body.defaultBranch if body.defaultBranch is not None else "main"
    if not valid_branch(branch):
        return Blocked(("invalid_branch",))
    if row.can_read is not True:
        return Blocked(("read_required",))
    permissions = {name: getattr(row, name) for name in ("can_read", "can_push", "can_open_pr")}
    now = ctx.sessions.clock()
    if check:
        return Recorded(
            {
                "url": url,
                "profileRef": body.profileRef,
                "defaultBranch": branch,
                "permissions": permissions,
                "checkedAt": now.isoformat(),
                "source": "profile",
            }
        )
    existing = conn.execute(select(binding.c.project_id).where(binding.c.identity == url).limit(1)).first()
    if existing is not None and existing.project_id != ctx.project_id:
        readable = conn.scalar(
            select(project_table.c.name)
            .join(project_member, project_member.c.project_id == project_table.c.id)
            .where(project_table.c.id == existing.project_id, project_member.c.actor_id == ctx.actor.id)
        )
        if readable is not None:
            return Conflict(
                "repository_already_bound",
                {"projectId": existing.project_id, "projectName": readable},
            )
        return Conflict("repository_already_bound")
    repo_id, op_id = uuid.uuid4().hex, uuid.uuid4().hex
    try:
        with conn.begin_nested():
            conn.execute(
                insert(binding).values(
                    project_id=ctx.project_id,
                    id=repo_id,
                    github_repo_id=expected_id,
                    url=url,
                    identity=url,
                    default_branch=branch,
                    profile_ref=body.profileRef,
                    permissions={name: None for name in permissions},
                    permission_revision=1,
                    epoch=1,
                    revision=1,
                    status="checking",
                )
            )
    except IntegrityError as error:
        if getattr(getattr(error.orig, "diag", None), "constraint_name", None) in {
            "uq_repository_binding_project",
            "uq_repository_binding_identity",
            "uq_repository_binding_github",
        }:
            return Conflict("repository_already_bound")
        raise
    conn.execute(
        insert(operation).values(
            project_id=ctx.project_id,
            id=op_id,
            repository_id=repo_id,
            action="check-access",
            status="running",
            epoch=1,
            previous_status="registered",
            started_at=now,
        )
    )
    enqueue(
        conn,
        ctx.project_id,
        "repository.check_access",
        f"repository.check_access:{op_id}",
        {"repositoryId": repo_id, "operationId": op_id, "epoch": 1},
    )
    append_event(
        conn,
        ctx.project_id,
        "repository",
        {
            "actor": ctx.actor.kind,
            "at": now.isoformat(),
            "action": "register",
            "repositoryId": repo_id,
            "operationId": op_id,
        },
        actor_id=ctx.actor.id,
    )
    return Recorded({"repositoryId": repo_id, "operationId": op_id}, 201)


router = APIRouter()
_PREFIX = "/api/v1/projects/{project_id}"


@router.post(_PREFIX + "/repositories")
def register(body: NewRepository, ctx: Annotated[CommandContext, Depends(command_context)]) -> Response:
    return run_command(ctx, "repository_register", "repositories", body, partial(_register, ctx, body, False))


@router.post(_PREFIX + "/repositories/check")
def check_access(body: NewRepository, ctx: Annotated[CommandContext, Depends(command_context)]) -> Response:
    return run_command(ctx, "repository_check", "repositories", body, partial(_register, ctx, body, True))


def _data(row: Row[Any]) -> dict[str, Any]:
    keys = (
        "project_id",
        "github_repo_id",
        "url",
        "default_branch",
        "profile_ref",
        "permissions",
        "permission_revision",
        "epoch",
        "revision",
        "status",
        "remote_sha",
        "checked_at",
        "check_source",
        "error_code",
    )
    data = {key: getattr(row, key) for key in keys}
    data["repository_id"] = row.id
    if data["checked_at"] is not None:
        data["checked_at"] = data["checked_at"].isoformat()
    return data


def _operation(row: Row[Any]) -> dict[str, Any]:
    keys = ("project_id", "repository_id", "action", "status", "epoch", "error_code", "trace_id")
    data = {key: getattr(row, key) for key in keys}
    data["operation_id"] = row.id
    return {
        "data": data,
        "startedAt": row.started_at.isoformat(),
        "finishedAt": row.finished_at.isoformat() if row.finished_at else None,
        "retryEligible": row.retry_eligible,
    }


def _find(conn: Connection, table: Table, project_id: str, object_id: str) -> Row[Any]:
    if "\x00" in object_id:
        raise missing()
    row = conn.execute(select(table).where(table.c.project_id == project_id, table.c.id == object_id)).first()
    if row is None:
        raise missing()
    return row


@router.get(_PREFIX + "/repositories")
def list_repositories(
    project_id: str,
    http: Request,
    actor: Annotated[Actor, Depends(require_actor)],
    cursor: str | None = None,
    limit: int = 50,
):
    with http.app.state.engine.connect() as conn:
        require_project(actor, project_id, conn)
        rows, next_cursor = page(
            conn,
            select(binding).where(binding.c.project_id == project_id),
            binding.c.id,
            binding.c.id,
            cursor=cursor,
            limit=limit,
            descending=False,
        )
        return {"items": [_data(row) for row in rows], "nextCursor": next_cursor}


@router.get(_PREFIX + "/repositories/{repository_id}")
def get_repository(
    project_id: str, repository_id: str, http: Request, actor: Annotated[Actor, Depends(require_actor)]
):
    with http.app.state.engine.begin() as conn:
        require_project(actor, project_id, conn)
        row = _find(conn, binding, project_id, repository_id)
        keys = conn.scalars(
            select(requests.c.key)
            .where(requests.c.project_id == project_id, requests.c.status.not_in(("merged", "cancelled")))
            .order_by(requests.c.key)
        ).all()
        return {
            "data": _data(row),
            "etag": etag_of(row.id, row.revision),
            "clonePath": row.clone_path if row.status in ("ready", "sync_failed") else None,
            "contextStale": row.context_stale,
            "canWrite": actor.kind == "owner",
            "codeMap": graph_state(
                conn, http.app.state.settings.data_dir, project_id, repository_id, row.remote_sha
            ),
            "activeRequestKeys": keys,
        }


@router.get(_PREFIX + "/repositories/{repository_id}/operations")
def list_operations(
    project_id: str,
    repository_id: str,
    http: Request,
    actor: Annotated[Actor, Depends(require_actor)],
    cursor: str | None = None,
    limit: int = 50,
):
    with http.app.state.engine.connect() as conn:
        require_project(actor, project_id, conn)
        _find(conn, binding, project_id, repository_id)
        statement = select(operation).where(
            operation.c.project_id == project_id, operation.c.repository_id == repository_id
        )
        rows, next_cursor = page(
            conn,
            statement,
            operation.c.started_at,
            operation.c.id,
            cursor=cursor,
            limit=limit,
            descending=True,
        )
        return {"items": [_operation(row) for row in rows], "nextCursor": next_cursor}


@router.get(_PREFIX + "/repository-operations/{operation_id}")
def get_operation(
    project_id: str, operation_id: str, http: Request, actor: Annotated[Actor, Depends(require_actor)]
):
    with http.app.state.engine.connect() as conn:
        require_project(actor, project_id, conn)
        return _operation(_find(conn, operation, project_id, operation_id))


@router.get(_PREFIX + "/repository-profiles")
def list_profiles(project_id: str, http: Request, actor: Annotated[Actor, Depends(require_actor)]):
    with http.app.state.engine.connect() as conn:
        require_project(actor, project_id, conn)
        return list(
            conn.scalars(
                select(profile.c.ref).where(profile.c.project_id == project_id).order_by(profile.c.ref)
            )
        )


router.include_router(actions_router)
router.include_router(github_token_router)
