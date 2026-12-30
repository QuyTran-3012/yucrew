"""Một nguồn và một version: nguồn gốc, quyết định, khác biệt, số đo."""

from typing import Any

from fastapi import Request, Response
from sqlalchemy import Connection, Row, exists, or_, select

from aegisflow.api.decisions import missing
from aegisflow.api.knowledge_queries import Reader, snapshot, source_item, sources_query
from aegisflow.api.knowledge_views import (
    Decision,
    Measurement,
    Origin,
    SourceDetail,
    VersionDetail,
    line_hunks,
)
from aegisflow.api.sessions import Actor
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.knowledge.catalog import source, version


def _member_of(actor: Actor):
    member = t.project_member.c
    return exists().where(member.project_id == t.knowledge_origin.c.project_id, member.actor_id == actor.id)


def _summary(row: Row[Any]) -> dict[str, Any]:
    return dict(
        versionId=row.id,
        number=row.number,
        digest=row.digest,
        revision=row.revision,
        status=row.status,
        title=row.title,
        holdReason=row.hold_reason,
        createdAt=row.created_at,
    )


def source_detail(
    source_id: str, http: Request, response: Response, actor: Reader, scope: str | None
) -> SourceDetail:
    origin, decision = t.knowledge_origin, t.knowledge_decision
    with snapshot(http, actor, scope, source_id) as conn:
        found = conn.execute(sources_query(scope)[0].where(source.c.id == source_id)).first()
        if found is None:
            raise missing()
        versions = conn.execute(
            select(version).where(version.c.source_id == source_id).order_by(version.c.number.desc())
        ).all()
        ids = [row.id for row in versions]
        origins = conn.execute(
            select(origin, t.request.c.key.label("request_key"), _member_of(actor).label("readable"))
            .select_from(origin)
            .outerjoin(
                t.request,
                (t.request.c.project_id == origin.c.project_id) & (t.request.c.id == origin.c.request_id),
            )
            .where(origin.c.version_id.in_(ids))
            .order_by(origin.c.seq)
        ).all()
        decisions = conn.execute(
            select(decision, t.actor.c.name.label("actor_name"))
            .join(t.actor, t.actor.c.id == decision.c.actor_id)
            .where(decision.c.version_id.in_(ids))
            .order_by(decision.c.seq)
        ).all()
    response.headers["ETag"] = etag_of(source_id, found.revision)
    shown = []
    for row in origins:
        hidden = row.path is None and not row.readable
        shown.append(
            Origin(
                versionId=row.version_id,
                path=row.path,
                requestKey=None if hidden else row.request_key,
                mergeSha=None if hidden else row.merge_sha,
                anotherProject=hidden,
            )
        )
    return SourceDetail.model_validate(
        dict(
            source=source_item(found),
            versions=tuple(_summary(row) for row in versions),
            origins=tuple(shown),
            decisions=tuple(
                Decision.model_validate(
                    dict(
                        versionId=row.version_id,
                        action=row.action,
                        actorName=row.actor_name,
                        revision=row.revision,
                        digest=row.digest,
                        revokeReason=row.revoke_reason,
                        acceptedUnmeasured=row.accepted_unmeasured,
                        time=row.created_at,
                    )
                )
                for row in decisions
            ),
        )
    )


def _measurement(conn: Connection, scope: str | None, digest: str) -> Measurement:
    """Lượt eval mới nhất của đúng digest; lượt của project khác không được tính."""
    run = t.evaluation_run
    row = conn.execute(
        select(run.c.id, run.c.verdict)
        .where(run.c.subject_version == digest, or_(run.c.project_id.is_(None), run.c.project_id == scope))
        .order_by(run.c.recorded_at.desc(), run.c.seq.desc())
        .limit(1)
    ).first()
    if row is None:
        return Measurement(state="not_measured", runId=None, verdict=None)
    return Measurement(state="measured", runId=row.id, verdict=row.verdict)


def _readable_body(conn: Connection, actor: Actor, version_id: str) -> str | None:
    """Nội dung của version nếu nguồn của nó dùng chung hoặc thuộc project người đọc là thành viên."""
    member = t.project_member.c
    mine = select(member.project_id).where(member.actor_id == actor.id)
    return conn.scalar(
        select(version.c.body)
        .join(source, source.c.id == version.c.source_id)
        .where(version.c.id == version_id, or_(source.c.project_id.is_(None), source.c.project_id.in_(mine)))
    )


def version_detail(
    version_id: str, http: Request, response: Response, actor: Reader, scope: str | None
) -> VersionDetail:
    with snapshot(http, actor, scope, version_id) as conn:
        row = conn.execute(
            select(version, source.c.served_version_id)
            .join(source, source.c.id == version.c.source_id)
            .where(version.c.id == version_id, source.c.project_id.is_not_distinct_from(scope))
        ).first()
        if row is None:
            raise missing()
        parent = None if row.parent_id is None else _readable_body(conn, actor, row.parent_id)
        served = None
        if row.served_version_id is not None:
            served = _readable_body(conn, actor, row.served_version_id)
        measurement = _measurement(conn, scope, row.digest)
    response.headers["ETag"] = etag_of(version_id, row.revision)
    return VersionDetail.model_validate(
        _summary(row)
        | dict(
            sourceId=row.source_id,
            tags=tuple(row.tags),
            body=row.body,
            parentId=None if parent is None else row.parent_id,
            parentDiff=None if parent is None else line_hunks(parent, row.body),
            servedDiff=None if served is None else line_hunks(served, row.body),
            measurement=measurement,
        )
    )
