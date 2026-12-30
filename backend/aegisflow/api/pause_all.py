"""Xem trước và tạm dừng toàn bộ request của một project."""

import hashlib
from functools import partial
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import Field
from sqlalchemy import Connection, exists, select
from starlette.responses import Response

from aegisflow.api.commands import CommandContext, Outcome, Recorded, Stale, command_context, run_command
from aegisflow.api.controls import pause_request
from aegisflow.api.project_lock import lock_project
from aegisflow.api.security import require_actor, require_project
from aegisflow.api.sessions import Actor
from aegisflow.api.views import View
from aegisflow.contracts.base import Contract, Revision, Sha256, canonical_json
from aegisflow.db import tables

_OPEN = ("intended", "unknown")
_AT_REST = ("merged", "cancelled", "failed", "paused")


class PauseAllRequest(View):
    id: str
    key: str
    title: str
    status: str
    revision: Revision
    running: bool


class InProgressRequest(PauseAllRequest):
    reason: Literal["merge_in_progress", "close_in_progress"]


class PauseAllPreview(View):
    requests: tuple[PauseAllRequest, ...]
    in_progress: tuple[InProgressRequest, ...] = Field(alias="inProgress")
    digest: Sha256


class PauseAllBody(Contract):
    digest: Sha256


class PauseAllResult(Contract):
    id: str
    key: str
    result: Literal["paused", "pausing", "merge_in_progress", "close_in_progress"]


def _digest(
    project_id: str,
    requests: tuple[PauseAllRequest, ...],
    in_progress: tuple[InProgressRequest, ...],
) -> str:
    """Digest chỉ từ định danh và revision của hai danh sách đã sắp xếp."""
    value = {
        "projectId": project_id,
        "requests": [[row.id, row.revision] for row in requests],
        "inProgress": [[row.id, row.revision] for row in in_progress],
    }
    return hashlib.sha256(canonical_json(value)).hexdigest()


def _preview(conn: Connection, project_id: str) -> PauseAllPreview:
    operation = tables.external_operation
    merging = exists(
        select(1).where(
            operation.c.project_id == project_id,
            operation.c.request_id == tables.request.c.id,
            operation.c.kind == "merge",
            operation.c.status.in_(_OPEN),
        )
    )
    closing = exists(
        select(1).where(
            operation.c.project_id == project_id,
            operation.c.request_id == tables.request.c.id,
            operation.c.kind == "close_pr",
            operation.c.status.in_(_OPEN),
        )
    )
    running = exists(
        select(1).where(
            tables.attempt.c.project_id == project_id,
            tables.attempt.c.request_id == tables.request.c.id,
            tables.attempt.c.ended_at.is_(None),
        )
    )
    rows = conn.execute(
        select(tables.request, merging.label("merging"), closing.label("closing"), running.label("running"))
        .where(
            tables.request.c.project_id == project_id,
            tables.request.c.draft.is_(False),
            tables.request.c.status.not_in(_AT_REST),
        )
        .order_by(tables.request.c.id)
    ).all()
    requests: list[PauseAllRequest] = []
    in_progress: list[InProgressRequest] = []
    for row in rows:
        value = dict(
            id=row.id,
            key=row.key,
            title=row.title,
            status=row.status,
            revision=row.revision,
            running=row.running,
        )
        if row.merging or row.closing:
            in_progress.append(
                InProgressRequest(**value, reason="merge_in_progress" if row.merging else "close_in_progress")
            )
        else:
            requests.append(PauseAllRequest(**value))
    target, blocked = tuple(requests), tuple(in_progress)
    return PauseAllPreview(requests=target, inProgress=blocked, digest=_digest(project_id, target, blocked))


router = APIRouter()
_PREFIX = "/api/v1/projects/{project_id}/requests/pause-all"


@router.get(_PREFIX, response_model=PauseAllPreview)
def preview_pause_all(
    project_id: str, http: Request, actor: Annotated[Actor, Depends(require_actor)]
) -> PauseAllPreview:
    with http.app.state.engine.connect() as conn:
        require_project(actor, project_id, conn)
        return _preview(conn, project_id)


def _pause_all(ctx: CommandContext, body: PauseAllBody, conn: Connection) -> Outcome:
    lock_project(conn, ctx.project_id)
    locked = conn.execute(
        select(tables.request)
        .where(tables.request.c.project_id == ctx.project_id)
        .order_by(tables.request.c.id)
        .with_for_update()
    ).all()
    by_id = {row.id: row for row in locked}
    preview = _preview(conn, ctx.project_id)
    if body.digest != preview.digest:
        revision = max((row.revision for row in (*preview.requests, *preview.in_progress)), default=1)
        return Stale(revision, f"/api/v1/projects/{ctx.project_id}/requests/pause-all")
    results: list[PauseAllResult] = []
    for item in preview.requests:
        outcome = pause_request(ctx, by_id[item.id], conn, merging=False, closing=False)
        if not isinstance(outcome, Recorded):
            return outcome
        results.append(
            PauseAllResult(id=item.id, key=item.key, result="pausing" if item.running else "paused")
        )
    results.extend(
        PauseAllResult(id=item.id, key=item.key, result=item.reason) for item in preview.in_progress
    )
    return Recorded({"results": [row.model_dump(mode="json") for row in results]})


@router.post(_PREFIX)
def pause_all(
    body: PauseAllBody,
    http: Request,
    ctx: Annotated[CommandContext, Depends(command_context)],
) -> Response:
    return run_command(ctx, "pause-all", "requests/pause-all", body, partial(_pause_all, ctx, body))
