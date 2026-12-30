"""Phạm vi và câu đọc dùng chung của API tri thức.

Người đọc thấy nguồn của project mình là thành viên và nguồn dùng chung. Không tồn tại, của project
khác và ngoài phạm vi đều trả cùng một 404.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Any

from fastapi import Depends, Request
from sqlalchemy import Connection, Row, select, true

from aegisflow.api.decisions import missing
from aegisflow.api.knowledge_views import SourceItem
from aegisflow.api.security import require_actor, require_project
from aegisflow.api.sessions import Actor
from aegisflow.knowledge.catalog import source, version

SHARED = "/api/v1/knowledge"
PROJECT = "/api/v1/projects/{project_id}/knowledge"
Reader = Annotated[Actor, Depends(require_actor)]


def shared_scope() -> None:
    return None


def project_scope(project_id: str) -> str:
    return project_id


@contextmanager
def snapshot(http: Request, actor: Actor, scope: str | None, *ids: str) -> Iterator[Connection]:
    with http.app.state.engine.connect() as base:
        conn = base.execution_options(isolation_level="REPEATABLE READ")
        with conn.begin():
            conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            if scope is not None:
                require_project(actor, scope, conn)
            if any("\x00" in value for value in ids):
                raise missing()
            yield conn


def sources_query(scope: str | None):
    """Nguồn trong phạm vi, ghép với version mới nhất và version đang phục vụ."""
    newest = (
        select(version)
        .where(version.c.source_id == source.c.id)
        .order_by(version.c.number.desc())
        .limit(1)
        .lateral("newest")
    )
    served = version.alias("served")
    query = (
        select(
            source,
            newest.c.id.label("newest_id"),
            newest.c.number,
            newest.c.digest,
            newest.c.revision.label("version_revision"),
            newest.c.status,
            newest.c.title,
            newest.c.hold_reason,
            served.c.number.label("served_number"),
            served.c.digest.label("served_digest"),
        )
        .select_from(source)
        .join(newest, true())
        .outerjoin(served, served.c.id == source.c.served_version_id)
        .where(source.c.project_id.is_not_distinct_from(scope))
    )
    return query, newest


def source_item(row: Row[Any]) -> SourceItem:
    served = None
    if row.served_version_id is not None:
        served = dict(versionId=row.served_version_id, number=row.served_number, digest=row.served_digest)
    return SourceItem.model_validate(
        dict(
            sourceId=row.id,
            projectId=row.project_id,
            kind=row.kind,
            stacks=tuple(row.stacks),
            versionRange=(row.version_low, row.version_high) if row.version_low is not None else None,
            revision=row.revision,
            revokedReason=row.revoked_reason,
            served=served,
            newest=dict(
                versionId=row.newest_id,
                number=row.number,
                digest=row.digest,
                revision=row.version_revision,
                status=row.status,
                title=row.title,
                holdReason=row.hold_reason,
            ),
        )
    )
