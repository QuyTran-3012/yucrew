"""Các danh sách và chi tiết đã phân trang của console."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select

from aegisflow.api.blobs import BlobStore
from aegisflow.api.console_rows import load_request_views
from aegisflow.api.decisions import missing
from aegisflow.api.errors import ApiError
from aegisflow.api.paging import decode_cursor, encode_cursor, page
from aegisflow.api.request_views import load_requests
from aegisflow.api.security import require_actor, require_project
from aegisflow.api.sessions import Actor
from aegisflow.api.views import (
    ArtifactView,
    AttemptView,
    GateView,
    RequestView,
    TaskView,
    VersionedView,
    View,
)
from aegisflow.contracts.usage import UsageRecord
from aegisflow.db import tables

router = APIRouter()
_PREFIX = "/api/v1/projects/{project_id}"


class RequestPage(View):
    items: tuple[RequestView, ...]
    nextCursor: str | None


class UsagePage(View):
    items: tuple[UsageRecord, ...]
    nextCursor: str | None


class RequestDetail(View):
    request: RequestView
    tasks: tuple[TaskView, ...]
    gates: tuple[GateView, ...]
    stageRuns: tuple[VersionedView, ...]
    attempts: tuple[AttemptView, ...]
    artifacts: tuple[ArtifactView, ...]


class RunDetail(View):
    stageRun: VersionedView
    attempts: tuple[AttemptView, ...]
    artifacts: tuple[ArtifactView, ...]


def _check_paging(limit: int, cursor: str | None) -> None:
    if not 1 <= limit <= 200:
        raise ApiError(422, "invalid_limit", "The limit is not valid")
    if cursor is not None:
        try:
            decode_cursor(cursor)
        except ValueError:
            raise ApiError(422, "invalid_cursor", "The cursor is not valid") from None


@router.get(_PREFIX + "/requests")
def list_requests(
    project_id: str,
    http: Request,
    actor: Annotated[Actor, Depends(require_actor)],
    cursor: str | None = None,
    limit: int = 50,
):
    _check_paging(limit, cursor)
    if "\x00" in project_id:
        raise missing()
    with http.app.state.engine.connect() as conn:
        require_project(actor, project_id, conn)
        rows, next_cursor = page(
            conn,
            select(tables.request).where(tables.request.c.project_id == project_id),
            tables.request.c.created_at,
            tables.request.c.id,
            cursor=cursor,
            limit=limit,
            descending=True,
        )
        views, _, _ = load_requests(conn, http.app.state.registry, project_id, rows)
        return RequestPage(items=views, nextCursor=next_cursor)


def request_rows(conn, project_id: str, request_id: str):
    row = conn.execute(
        select(tables.request).where(
            tables.request.c.project_id == project_id, tables.request.c.id == request_id
        )
    ).first()
    if row is None:
        raise missing()
    return [row]


@router.get(_PREFIX + "/requests/{request_id}")
def request_detail(
    project_id: str, request_id: str, http: Request, actor: Annotated[Actor, Depends(require_actor)]
) -> RequestDetail:
    if "\x00" in project_id or "\x00" in request_id:
        raise missing()
    with http.app.state.engine.connect() as base:
        conn = base.execution_options(isolation_level="REPEATABLE READ")
        with conn.begin():
            conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            require_project(actor, project_id, conn)
            views = load_request_views(
                conn,
                http.app.state.registry,
                BlobStore(http.app.state.settings.data_dir),
                project_id,
                request_rows(conn, project_id, request_id),
                http.app.state.settings,
            )
            return RequestDetail(
                request=views["requests"][0],
                **{key: views[key] for key in ("tasks", "gates", "stageRuns", "attempts", "artifacts")},
            )


@router.get(_PREFIX + "/stage-runs/{stage_run_id}")
def stage_run_detail(
    project_id: str, stage_run_id: str, http: Request, actor: Annotated[Actor, Depends(require_actor)]
) -> RunDetail:
    if "\x00" in project_id or "\x00" in stage_run_id:
        raise missing()
    with http.app.state.engine.connect() as base:
        conn = base.execution_options(isolation_level="REPEATABLE READ")
        with conn.begin():
            conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            require_project(actor, project_id, conn)
            run = conn.execute(
                select(tables.stage_run).where(
                    tables.stage_run.c.project_id == project_id, tables.stage_run.c.id == stage_run_id
                )
            ).first()
            if run is None:
                raise missing()
            views = load_request_views(
                conn,
                http.app.state.registry,
                BlobStore(http.app.state.settings.data_dir),
                project_id,
                request_rows(conn, project_id, run.request_id),
                http.app.state.settings,
            )
            return RunDetail(
                stageRun=next(item for item in views["stageRuns"] if item.data.stage_run_id == stage_run_id),
                attempts=tuple(item for item in views["attempts"] if item.data.stage_run_id == stage_run_id),
                artifacts=tuple(
                    item for item in views["artifacts"] if item.data.stage_run_id == stage_run_id
                ),
            )


@router.get(_PREFIX + "/usage")
def list_usage(
    project_id: str,
    http: Request,
    actor: Annotated[Actor, Depends(require_actor)],
    cursor: str | None = None,
    limit: int = 50,
):
    _check_paging(limit, cursor)
    if "\x00" in project_id:
        raise missing()
    with http.app.state.engine.connect() as conn:
        require_project(actor, project_id, conn)
        rows, next_cursor = page(
            conn,
            select(tables.usage_record).where(tables.usage_record.c.project_id == project_id),
            tables.usage_record.c.seq,
            tables.usage_record.c.id,
            cursor=cursor,
            limit=limit,
            descending=True,
        )
        return UsagePage(
            items=tuple(UsageRecord.model_validate(row.payload) for row in rows),
            nextCursor=encode_cursor(str(rows[-1].seq), rows[-1].id) if next_cursor else None,
        )
