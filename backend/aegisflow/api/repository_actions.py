"""Các lệnh thay đổi repository."""

import logging
import uuid
from functools import partial
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from sqlalchemy import Connection, delete, insert, or_, select, update
from starlette.responses import Response

from aegisflow.api.commands import (
    Blocked,
    CommandContext,
    Outcome,
    Pending,
    Recorded,
    check_version,
    command_context,
    run_command,
)
from aegisflow.api.controls import VersionBody
from aegisflow.api.decisions import change, lock_row
from aegisflow.api.repository_rules import valid_branch
from aegisflow.contracts.base import Flag
from aegisflow.db.tables import repository_binding as binding
from aegisflow.db.tables import repository_operation as operation
from aegisflow.db.tables import repository_profile as profile
from aegisflow.db.tables import request
from aegisflow.events import append_event, enqueue

type Action = Literal["check-access", "clone", "sync", "disable", "enable", "archive", "profile"]

log = logging.getLogger(__name__)


class ProfileBody(VersionBody):
    profileRef: str | None = None
    defaultBranch: str | None = None


class CodeMapBody(VersionBody):
    enabled: Flag


def _code_map(ctx: CommandContext, repository_id: str, body: CodeMapBody, conn: Connection) -> Outcome:
    from aegisflow.orchestration.code_graph import live_request_reference, queue

    row = lock_row(conn, binding, ctx.project_id, id=repository_id)
    failed = check_version(repository_id, row.revision, if_match=ctx.if_match, seen_revision=body.revision)
    if failed:
        return failed
    if row.archived_at is not None:
        return Blocked(("repository_disabled",))
    change(conn, binding, row, code_map=body.enabled)
    if not body.enabled:
        from aegisflow.db.tables import code_graph

        conn.execute(
            update(code_graph)
            .where(
                code_graph.c.project_id == ctx.project_id,
                code_graph.c.repository_id == repository_id,
                code_graph.c.state == "queued",
                or_(code_graph.c.sha256.is_not(None), live_request_reference()),
            )
            .values(state="failed", error_code="code_map_disabled", retry_at=None)
        )
        conn.execute(
            delete(code_graph).where(
                code_graph.c.project_id == ctx.project_id,
                code_graph.c.repository_id == repository_id,
                code_graph.c.state == "queued",
            )
        )
    if body.enabled and row.remote_sha is not None and row.status == "ready":
        from aegisflow.db.tables import code_graph

        conn.execute(
            update(code_graph)
            .where(
                code_graph.c.project_id == ctx.project_id,
                code_graph.c.repository_id == repository_id,
                code_graph.c.state == "failed",
                code_graph.c.error_code == "code_map_disabled",
                or_(code_graph.c.commit_sha == row.remote_sha, live_request_reference()),
            )
            .values(state="queued", error_code=None, attempts=0, retry_at=None)
        )
        queue(conn, ctx.project_id, repository_id, row.remote_sha, "connected")
    return Recorded({"repositoryId": repository_id})


def _rebuild_map(ctx: CommandContext, repository_id: str, body: VersionBody, conn: Connection) -> Outcome:
    from aegisflow.orchestration.code_graph import queue

    row = lock_row(conn, binding, ctx.project_id, id=repository_id)
    failed = check_version(repository_id, row.revision, if_match=ctx.if_match, seen_revision=body.revision)
    if failed:
        return failed
    if not row.code_map or row.status != "ready" or row.remote_sha is None or row.archived_at is not None:
        return Blocked(("code_map_unavailable",))
    queue(conn, ctx.project_id, repository_id, row.remote_sha, "manual")
    return Recorded({"repositoryId": repository_id})


def _action(
    ctx: CommandContext, action: Action, repository_id: str, body: VersionBody, conn: Connection
) -> Outcome:
    row = lock_row(conn, binding, ctx.project_id, id=repository_id)
    failed = check_version(repository_id, row.revision, if_match=ctx.if_match, seen_revision=body.revision)
    if failed:
        return failed
    if conn.scalar(
        select(operation.c.id)
        .where(
            operation.c.project_id == ctx.project_id,
            operation.c.repository_id == repository_id,
            operation.c.status == "running",
        )
        .limit(1)
    ):
        return Blocked(("repository_busy",))
    if row.status == "archived":
        return Blocked(("repository_disabled",))
    now = ctx.sessions.clock()
    op_id = None
    if action == "profile":
        assert isinstance(body, ProfileBody)
        if body.profileRef is None and body.defaultBranch is None:
            return Blocked(("invalid_input",))
        if body.profileRef is not None and (
            "\x00" in body.profileRef
            or conn.scalar(
                select(profile.c.ref).where(
                    profile.c.project_id == ctx.project_id, profile.c.ref == body.profileRef
                )
            )
            is None
        ):
            return Blocked(("profile_unavailable",))
        values: dict[str, object] = {"epoch": row.epoch + 1}
        if body.profileRef is not None:
            values.update(
                profile_ref=body.profileRef,
                permissions={"can_read": None, "can_push": None, "can_open_pr": None},
                checked_at=None,
                check_source=None,
                permission_revision=row.permission_revision + 1,
            )
        if body.defaultBranch is not None:
            if not valid_branch(body.defaultBranch):
                return Blocked(("invalid_branch",))
            values["default_branch"] = body.defaultBranch
        change(conn, binding, row, **values)
        outcome: Outcome = Recorded({"repositoryId": repository_id})
    else:
        if action == "archive":
            keys = tuple(
                conn.scalars(
                    select(request.c.key)
                    .where(
                        request.c.project_id == ctx.project_id,
                        request.c.status.not_in(("merged", "cancelled")),
                    )
                    .order_by(request.c.key)
                )
            )
            if keys:
                return Blocked(("active_requests",), keys)
        if action == "enable" and row.status != "disabled":
            return Blocked(("not_applicable",))
        short = action in ("disable", "enable", "archive")
        if not short:
            if row.status == "disabled":
                return Blocked(("repository_disabled",))
            readable = conn.scalar(
                select(profile.c.can_read).where(
                    profile.c.project_id == ctx.project_id, profile.c.ref == row.profile_ref
                )
            )
            if action != "check-access" and readable is not True:
                return Blocked(("read_required",))
            if action == "sync" and (not row.clone_path or row.status == "clone_failed"):
                return Blocked(("clone_required",))
        if action == "enable":
            status = {
                "clone_failed": "clone_failed",
                "sync_failed": "sync_failed",
                "read_required": "permission_denied",
                "repository_already_bound": "permission_denied",
                "repository_identity_changed": "permission_denied",
            }.get(row.error_code, "ready" if row.clone_path else "registered")
        else:
            status = {
                "disable": "disabled",
                "archive": "archived",
                "check-access": "checking",
                "clone": "cloning",
                "sync": "syncing",
            }[action]
        epoch = row.epoch + 1 if short else row.epoch
        values = {"status": status, "epoch": epoch}
        if action == "archive":
            values["archived_at"] = now
        change(conn, binding, row, **values)
        if action == "archive":
            from aegisflow.db.tables import code_graph

            conn.execute(
                delete(code_graph).where(
                    code_graph.c.project_id == ctx.project_id, code_graph.c.repository_id == repository_id
                )
            )
        op_id = uuid.uuid4().hex
        conn.execute(
            insert(operation).values(
                project_id=ctx.project_id,
                id=op_id,
                repository_id=repository_id,
                action=action,
                status="succeeded" if short else "running",
                epoch=epoch,
                previous_status=row.status,
                started_at=now,
                finished_at=now if short else None,
            )
        )
        if short:
            outcome = Recorded({"repositoryId": repository_id, "operationId": op_id})
        else:
            topic = "repository." + action.replace("-", "_")
            enqueue(
                conn,
                ctx.project_id,
                topic,
                f"{topic}:{op_id}",
                {"repositoryId": repository_id, "operationId": op_id, "epoch": epoch},
            )
            outcome = Pending(f"/api/v1/projects/{ctx.project_id}/repository-operations/{op_id}")
    append_event(
        conn,
        ctx.project_id,
        "repository",
        {
            "actor": ctx.actor.kind,
            "at": now.isoformat(),
            "action": action,
            "repositoryId": repository_id,
            "operationId": op_id,
        },
        actor_id=ctx.actor.id,
    )
    return outcome


router = APIRouter()


@router.post("/api/v1/projects/{project_id}/repositories/{repository_id}/code-map")
def set_code_map(
    repository_id: str,
    body: CodeMapBody,
    http: Request,
    ctx: Annotated[CommandContext, Depends(command_context)],
) -> Response:
    response = run_command(
        ctx,
        "repository_code_map",
        f"repositories/{repository_id}/code-map",
        body,
        partial(_code_map, ctx, repository_id, body),
    )
    if response.status_code == 200:
        from aegisflow.admin.graph_retention import collect_graph_refs

        collect_graph_refs(
            ctx.engine, http.app.state.settings.data_dir, target=(ctx.project_id, repository_id)
        )
    return response


@router.post("/api/v1/projects/{project_id}/repositories/{repository_id}/code-map/rebuild")
def rebuild_code_map(
    repository_id: str, body: VersionBody, ctx: Annotated[CommandContext, Depends(command_context)]
) -> Response:
    return run_command(
        ctx,
        "repository_code_map_rebuild",
        f"repositories/{repository_id}/code-map/rebuild",
        body,
        partial(_rebuild_map, ctx, repository_id, body),
    )


@router.post("/api/v1/projects/{project_id}/repositories/{repository_id}/profile")
def set_profile(
    repository_id: str, body: ProfileBody, ctx: Annotated[CommandContext, Depends(command_context)]
) -> Response:
    return run_command(
        ctx,
        "repository_profile",
        f"repositories/{repository_id}/profile",
        body,
        partial(_action, ctx, "profile", repository_id, body),
    )


@router.post("/api/v1/projects/{project_id}/repositories/{repository_id}/{action}")
def act(
    repository_id: str,
    action: Literal["check-access", "clone", "sync", "disable", "enable", "archive"],
    body: VersionBody,
    http: Request,
    ctx: Annotated[CommandContext, Depends(command_context)],
) -> Response:
    response = run_command(
        ctx,
        "repository_" + action.replace("-", "_"),
        f"repositories/{repository_id}/{action}",
        body,
        partial(_action, ctx, action, repository_id, body),
    )
    if action == "archive" and response.status_code == 200:
        from aegisflow.admin.graph_retention import collect_graphs

        try:
            collect_graphs(
                ctx.engine,
                http.app.state.settings.data_dir,
                archived_only=True,
                target=(ctx.project_id, repository_id),
            )
        except Exception as error:
            log.warning("graph_cleanup %s", type(error).__name__)
    return response
