"""Đọc và thay tập phụ thuộc của request."""

from functools import partial
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy import Connection, exists, select
from starlette.responses import Response

from aegisflow.api.commands import (
    Blocked,
    CommandContext,
    Outcome,
    Recorded,
    check_version,
    command_context,
    run_command,
)
from aegisflow.api.decisions import change, lock_row, missing
from aegisflow.api.project_lock import lock_project
from aegisflow.api.security import require_actor, require_project
from aegisflow.api.sessions import Actor
from aegisflow.contracts.base import Contract, Revision
from aegisflow.db import tables as t
from aegisflow.events import append_event
from aegisflow.orchestration.dependencies import DependencyError, set_dependencies, waiting_on


class Dependency(Contract):
    id: str
    key: str
    title: str
    status: str


class Needed(Dependency):
    satisfied: bool


class Dependencies(Contract):
    revision: Revision
    editable: bool
    needs: tuple[Needed, ...]
    neededBy: tuple[Dependency, ...]


class DependenciesBody(Contract):
    needs: tuple[str, ...]
    seenRevision: Revision


router = APIRouter()


@router.get("/api/v1/projects/{project_id}/requests/{request_id}/dependencies")
def get_dependencies(
    project_id: str, request_id: str, http: Request, actor: Annotated[Actor, Depends(require_actor)]
) -> Dependencies:
    if "\x00" in project_id or "\x00" in request_id:
        raise missing()
    with http.app.state.engine.connect() as base:
        conn = base.execution_options(isolation_level="REPEATABLE READ")
        with conn.begin():
            conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            require_project(actor, project_id, conn)
            current = conn.execute(
                select(t.request).where(t.request.c.project_id == project_id, t.request.c.id == request_id)
            ).first()
            if current is None:
                raise missing()
            has_run = conn.scalar(
                select(
                    exists().where(
                        t.stage_run.c.project_id == project_id, t.stage_run.c.request_id == request_id
                    )
                )
            )
            d, r = t.request_dependency, t.request
            edges = conn.execute(
                select(d.c.request_id, d.c.needs_request_id, r.c.id, r.c.key, r.c.title, r.c.status)
                .join(
                    r,
                    (r.c.project_id == d.c.project_id)
                    & (
                        ((d.c.request_id == request_id) & (r.c.id == d.c.needs_request_id))
                        | ((d.c.needs_request_id == request_id) & (r.c.id == d.c.request_id))
                    ),
                )
                .where(d.c.project_id == project_id)
                .order_by(r.c.key)
            ).all()
            waiting = {row.id for row in waiting_on(conn, current)}
            needs = tuple(
                Needed(
                    id=row.id,
                    key=row.key,
                    title=row.title,
                    status=row.status,
                    satisfied=row.id not in waiting,
                )
                for row in edges
                if row.request_id == request_id
            )
            needed_by = tuple(
                Dependency(id=row.id, key=row.key, title=row.title, status=row.status)
                for row in edges
                if row.needs_request_id == request_id
            )
            return Dependencies(
                revision=current.revision,
                editable=current.base_sha is None and not has_run,
                needs=needs,
                neededBy=needed_by,
            )


def _replace(ctx: CommandContext, request_id: str, body: DependenciesBody, conn: Connection) -> Outcome:
    lock_project(conn, ctx.project_id)
    current = lock_row(conn, t.request, ctx.project_id, id=request_id)
    failure = check_version(
        request_id, current.revision, if_match=ctx.if_match, seen_revision=body.seenRevision
    )
    if failure:
        return failure
    before = tuple(
        conn.scalars(
            select(t.request_dependency.c.needs_request_id)
            .where(
                t.request_dependency.c.project_id == ctx.project_id,
                t.request_dependency.c.request_id == request_id,
            )
            .order_by(t.request_dependency.c.needs_request_id)
        )
    )
    after = tuple(sorted(set(body.needs)))
    if any("\x00" in value for value in body.needs):
        return Blocked(("dependency_unknown",))
    try:
        if before == after and len(body.needs) <= 20:
            if current.base_sha is not None or conn.scalar(
                select(
                    exists().where(
                        t.stage_run.c.project_id == ctx.project_id, t.stage_run.c.request_id == request_id
                    )
                )
            ):
                raise DependencyError("dependency_locked")
            return Recorded({"requestId": request_id, "revision": current.revision})
        set_dependencies(conn, ctx.project_id, request_id, body.needs, ctx.actor.id)
    except DependencyError as error:
        return Blocked((error.code,))
    now = ctx.sessions.clock()
    change(conn, t.request, current, updated_at=now)
    revision = current.revision + 1
    append_event(
        conn,
        ctx.project_id,
        "request.dependencies_changed",
        {"requestId": request_id, "before": list(before), "after": list(after)},
        actor_id=ctx.actor.id,
    )
    return Recorded({"requestId": request_id, "revision": revision})


@router.put("/api/v1/projects/{project_id}/requests/{request_id}/dependencies")
def replace_dependencies(
    request_id: str, body: DependenciesBody, ctx: Annotated[CommandContext, Depends(command_context)]
) -> Response:
    return run_command(
        ctx,
        "dependencies",
        f"requests/{request_id}/dependencies",
        body,
        partial(_replace, ctx, request_id, body),
    )
