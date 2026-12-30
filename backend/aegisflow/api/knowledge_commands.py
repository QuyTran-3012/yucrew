"""Lệnh vòng đời tri thức của chủ dự án, trên đúng revision và digest đã xem."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from pydantic import Field
from sqlalchemy import Connection, Row, insert, select

from aegisflow.api.decisions import change
from aegisflow.api.knowledge_queries import PROJECT, SHARED, project_scope, shared_scope
from aegisflow.api.knowledge_run import RevokeBody, Seen, source_command, version_command
from aegisflow.api.security import writer
from aegisflow.api.sessions import Actor
from aegisflow.db import tables as t
from aegisflow.knowledge import publish, revoke
from aegisflow.knowledge.catalog import Content, KnowledgeRefused, add_version, source
from aegisflow.knowledge.search import Entry, Query, search

_Line = Annotated[str, Field(strict=True, max_length=200, pattern=r"^[^\x00]*[^\s\x00][^\x00]*$")]


class DraftBody(Seen):
    title: _Line
    tags: Annotated[tuple[_Line, ...], Field(max_length=20)] = ()
    body: Annotated[str, Field(strict=True, max_length=100_000, pattern=r"^[^\x00]*[^\s\x00][^\x00]*$")]


class PublishBody(Seen):
    sourceRevision: Annotated[int, Field(strict=True, ge=1)]
    acceptUnmeasured: bool = False


def prove_servable(conn: Connection, row: Row[Any]) -> None:
    """Không lưu chỉ mục: chỉ chứng minh bản này dựng được `Entry` và bộ tìm kiếm nhận nó."""
    owner = conn.execute(select(source).where(source.c.id == row.source_id)).one()
    versions = (owner.version_low, owner.version_high) if owner.version_low is not None else None
    entry = Entry(
        id=owner.id,
        version=row.number,
        project_id=owner.project_id,
        stacks=tuple(owner.stacks),
        version_range=versions,
        tags=tuple(row.tags),
        title=row.title,
        body=row.body,
        digest=row.digest,
        state="approved",
    )
    query = Query(
        project_id=owner.project_id or "shared",
        stack=entry.stacks[0],
        stack_version=versions[0] if versions else None,
        text=row.title,
        limit=1,
    )
    if search((entry,), query, max_tokens=1_000_000).dropped:
        raise ValueError("not_servable")


def _new_draft(conn: Connection, owner: Row[Any], parent: Row[Any], body: DraftBody) -> dict[str, Any]:
    """Văn bản chủ dự án đã sửa; giữ nguyên nguồn gốc của bản cha."""
    if owner.revoked_at is not None:
        raise KnowledgeRefused("revoked")
    content = Content(title=body.title, tags=body.tags, body=body.body)
    change(conn, source, owner)  # hai bản nháp từ cùng một màn hình thì bản sau thấy đã cũ
    draft = add_version(conn, owner.id, parent.number + 1, parent.id, content)
    origin = t.knowledge_origin
    fields = ("path", "project_id", "request_id", "merge_sha", "artifact_id")
    values = [origin.c[name] for name in fields]
    for row in conn.execute(select(*values).where(origin.c.version_id == parent.id).order_by(origin.c.seq)):
        conn.execute(insert(origin).values(version_id=draft.version_id, **row._mapping))
    return {"versionId": draft.version_id, "number": draft.number, "digest": draft.digest}


Writer = Annotated[Actor, Depends(writer)]


def _routes(prefix: str, scope_of: Any) -> APIRouter:
    routes = APIRouter(prefix=prefix)

    @routes.post("/sources/{source_id}/drafts")
    def draft(
        source_id: str, body: DraftBody, http: Request, actor: Writer, scope: str | None = Depends(scope_of)
    ) -> Response:
        def act(conn: Connection, owner: Row[Any], newest: Row[Any]):
            return _new_draft(conn, owner, newest, body)

        return source_command(http, actor, scope, "draft", source_id, body, act)

    @routes.post("/sources/{source_id}/revoke")
    def revoke_source(
        source_id: str, body: RevokeBody, http: Request, actor: Writer, scope: str | None = Depends(scope_of)
    ) -> Response:
        def act(conn: Connection, owner: Row[Any], newest: Row[Any]):
            revoke.revoke_source(conn, scope, source_id, reason=body.reason, actor_id=actor.id)

        rights = body.reason == "rights"
        return source_command(http, actor, scope, "revoke_source", source_id, body, act, rights=rights)

    @routes.post("/versions/{version_id}/submit")
    def submit(
        version_id: str, body: Seen, http: Request, actor: Writer, scope: str | None = Depends(scope_of)
    ) -> Response:
        def act(conn: Connection, row: Row[Any]):
            publish.submit(conn, scope, version_id, digest=body.digest, revision=body.revision)

        return version_command(http, actor, scope, "submit", version_id, body, act)

    @routes.post("/versions/{version_id}/approve")
    def approve(
        version_id: str, body: Seen, http: Request, actor: Writer, scope: str | None = Depends(scope_of)
    ) -> Response:
        def act(conn: Connection, row: Row[Any]):
            publish.approve(
                conn, scope, version_id, digest=body.digest, revision=body.revision, actor_id=actor.id
            )

        return version_command(http, actor, scope, "approve", version_id, body, act)

    @routes.post("/versions/{version_id}/publish")
    def release(
        version_id: str,
        body: PublishBody,
        http: Request,
        actor: Writer,
        scope: str | None = Depends(scope_of),
    ) -> Response:
        def act(conn: Connection, row: Row[Any]):
            publish.publish(
                conn,
                scope,
                version_id,
                digest=body.digest,
                revision=body.revision,
                source_revision=body.sourceRevision,
                actor_id=actor.id,
                index=prove_servable,
                accept_unmeasured=body.acceptUnmeasured,
            )

        return version_command(http, actor, scope, "publish", version_id, body, act)

    @routes.post("/versions/{version_id}/revoke")
    def revoke_one(
        version_id: str, body: RevokeBody, http: Request, actor: Writer, scope: str | None = Depends(scope_of)
    ) -> Response:
        def act(conn: Connection, row: Row[Any]):
            revoke.revoke_version(conn, scope, version_id, reason=body.reason, actor_id=actor.id)

        rights = body.reason == "rights"
        return version_command(http, actor, scope, "revoke_version", version_id, body, act, rights=rights)

    return routes


project_router = _routes(PROJECT, project_scope)
shared_router = _routes(SHARED, shared_scope)


@project_router.post("/versions/{version_id}/share")
def share(
    project_id: str,
    version_id: str,
    body: Seen,
    http: Request,
    actor: Annotated[Actor, Depends(writer)],
) -> Response:
    def act(conn: Connection, row: Row[Any]) -> dict[str, Any]:
        copy = publish.share(
            conn, project_id, version_id, digest=body.digest, revision=body.revision, actor_id=actor.id
        )
        return {"copySourceId": copy.source_id, "copyVersionId": copy.version_id}

    return version_command(http, actor, project_id, "share", version_id, body, act)
