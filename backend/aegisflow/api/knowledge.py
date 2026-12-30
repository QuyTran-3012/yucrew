"""Route đọc tri thức. Lệnh ở `knowledge_commands`."""

from typing import Annotated, Any, cast

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import select

from aegisflow.api.knowledge_detail import source_detail, version_detail
from aegisflow.api.knowledge_queries import (
    PROJECT,
    SHARED,
    Reader,
    project_scope,
    shared_scope,
    snapshot,
    source_item,
    sources_query,
)
from aegisflow.api.knowledge_views import (
    Kind,
    ProposalItem,
    ProposalList,
    SourceDetail,
    SourceList,
    Status,
    VersionDetail,
)
from aegisflow.api.paging import page
from aegisflow.context.agent_proposals import belongs_to_registry
from aegisflow.db import tables as t
from aegisflow.effective_settings import active_knowledge, effective, knowledge_for
from aegisflow.knowledge.catalog import source

Limit = Annotated[int, Query(ge=1, le=200)]


def proposals(
    project_id: str, http: Request, actor: Reader, cursor: str | None = None, limit: Limit = 50
) -> ProposalList:
    artifact, run = t.artifact, t.stage_run
    query = (
        select(
            artifact.c.id,
            artifact.c.created_at,
            artifact.c.content,
            t.request.c.key,
            t.attempt.c.subject_version,
        )
        .join(
            t.request,
            (t.request.c.project_id == artifact.c.project_id) & (t.request.c.id == artifact.c.request_id),
        )
        .join(run, (run.c.project_id == artifact.c.project_id) & (run.c.id == artifact.c.stage_run_id))
        .outerjoin(
            t.attempt,
            (t.attempt.c.project_id == artifact.c.project_id) & (t.attempt.c.id == artifact.c.attempt_id),
        )
        .where(
            artifact.c.project_id == project_id,
            artifact.c.kind == "lessons",
            artifact.c.content.is_not(None),
            run.c.status == "succeeded",
            run.c.reason.is_distinct_from("superseded"),
        )
    )
    with snapshot(http, actor, project_id) as conn:
        rows, following = page(
            conn,
            cast(Any, query),
            artifact.c.created_at,
            artifact.c.id,
            cursor=cursor,
            limit=limit,
            descending=True,
        )
    roles = {key: stage.role for key, stage in http.app.state.registry.stages.items() if stage.kind == "llm"}
    return ProposalList(
        items=tuple(
            ProposalItem(
                requestKey=row.key, target=item["target"], change=item["change"], time=row.created_at
            )
            for row in rows
            for item in row.content["proposals"]
            if not belongs_to_registry(item, roles, row.subject_version)
        ),
        nextCursor=following,
    )


def _routes(prefix: str, scope_of: Any) -> APIRouter:
    routes = APIRouter(prefix=prefix)

    @routes.get("/sources", response_model=SourceList)
    def sources(
        http: Request,
        actor: Reader,
        scope: str | None = Depends(scope_of),
        status: Status | None = None,
        kind: Kind | None = None,
        stack: Annotated[str | None, Query(max_length=100, pattern=r"^[^\x00]*$")] = None,
        waiting: bool = False,
        cursor: str | None = None,
        limit: Limit = 50,
    ) -> SourceList:
        """`status` và `waiting` (chờ duyệt hoặc chờ xuất bản) xét trên version mới nhất."""
        query, newest = sources_query(scope)
        if status is not None:
            query = query.where(newest.c.status == status)
        if kind is not None:
            query = query.where(source.c.kind == kind)
        if stack is not None:
            query = query.where(source.c.stacks.contains([stack]))
        if waiting:
            query = query.where(newest.c.status.in_(("pending", "approved")))
        with snapshot(http, actor, scope) as conn:
            current = effective(conn, http.app.state.settings)
            certified = active_knowledge(conn, http.app.state.settings, http.app.state.agent_bundle)
            retrieval = knowledge_for(current, certified)
            rows, following = page(
                conn,
                cast(Any, query),
                source.c.created_at,
                source.c.id,
                cursor=cursor,
                limit=limit,
                descending=True,
            )
        return SourceList(
            items=tuple(source_item(row) for row in rows),
            nextCursor=following,
            retrieval=retrieval,
        )

    @routes.get("/sources/{source_id}", response_model=SourceDetail)
    def one_source(
        source_id: str,
        http: Request,
        response: Response,
        actor: Reader,
        scope: str | None = Depends(scope_of),
    ) -> SourceDetail:
        return source_detail(source_id, http, response, actor, scope)

    @routes.get("/versions/{version_id}", response_model=VersionDetail)
    def one_version(
        version_id: str,
        http: Request,
        response: Response,
        actor: Reader,
        scope: str | None = Depends(scope_of),
    ) -> VersionDetail:
        return version_detail(version_id, http, response, actor, scope)

    return routes


project_router = _routes(PROJECT, project_scope)
project_router.add_api_route("/proposals", proposals, response_model=ProposalList)
shared_router = _routes(SHARED, shared_scope)
