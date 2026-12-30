"""Các lệnh thay đổi repository."""

import uuid
from functools import partial
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from sqlalchemy import Connection, insert, select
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
from aegisflow.db.tables import repository_binding as binding
from aegisflow.db.tables import repository_operation as operation
from aegisflow.db.tables import repository_profile as profile
from aegisflow.db.tables import request
from aegisflow.events import append_event, enqueue

type Action = Literal["check-access", "clone", "sync", "disable", "enable", "archive", "profile"]


class ProfileBody(VersionBody):
    profileRef: str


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
        if (
            "\x00" in body.profileRef
            or conn.scalar(
                select(profile.c.ref).where(
                    profile.c.project_id == ctx.project_id, profile.c.ref == body.profileRef
                )
            )
            is None
        ):
            return Blocked(("profile_unavailable",))
        change(
            conn,
            binding,
            row,
            profile_ref=body.profileRef,
            permissions={"can_read": None, "can_push": None, "can_open_pr": None},
            checked_at=None,
            check_source=None,
            permission_revision=row.permission_revision + 1,
            epoch=row.epoch + 1,
        )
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
    ctx: Annotated[CommandContext, Depends(command_context)],
) -> Response:
    return run_command(
        ctx,
        "repository_" + action.replace("-", "_"),
        f"repositories/{repository_id}/{action}",
        body,
        partial(_action, ctx, action, repository_id, body),
    )
