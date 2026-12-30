"""Cảnh báo phạm vi plan cùng project."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import distinct_on

from aegisflow.api.decisions import missing
from aegisflow.api.lists import request_rows
from aegisflow.api.security import require_actor, require_project
from aegisflow.api.sessions import Actor
from aegisflow.api.views import View
from aegisflow.db import tables
from aegisflow.delivery.carryover import sensitive_class
from aegisflow.portfolio.conflicts import overlap

router = APIRouter()


class Conflict(View):
    id: str
    key: str
    title: str
    status: str
    planVersion: int
    files: tuple[tuple[str, str], ...]
    filesCount: int
    shared: tuple[str, ...]
    dependsOn: Literal["this", "other"] | None


class Conflicts(View):
    planVersion: int | None
    items: tuple[Conflict, ...]


def _paths(payload: dict) -> tuple[str, ...]:
    return tuple(dict.fromkeys(path for task in payload["tasks"] for path in task["allowed_files"]))


def _classes(paths: tuple[str, ...]) -> set[str]:
    """Theo tên trong plan; mẫu rộng như src/** không tính, nếu không cặp nào cũng bị báo."""
    return {value for path in paths if (value := sensitive_class(path)) is not None}


def _reachable(start: str, edges: dict[str, set[str]]) -> set[str]:
    seen: set[str] = set()
    pending = [start]
    while pending:
        for node in edges.get(pending.pop(), set()) - seen:
            seen.add(node)
            pending.append(node)
    return seen


@router.get("/api/v1/projects/{project_id}/requests/{request_id}/conflicts")
def conflicts(
    project_id: str, request_id: str, http: Request, actor: Annotated[Actor, Depends(require_actor)]
) -> Conflicts:
    if "\x00" in project_id or "\x00" in request_id:
        raise missing()
    with http.app.state.engine.connect() as base:
        conn = base.execution_options(isolation_level="REPEATABLE READ")
        with conn.begin():
            conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            require_project(actor, project_id, conn)
            request_rows(conn, project_id, request_id)
            p, r, d = tables.plan, tables.request, tables.request_dependency
            open_request = ~r.c.draft & r.c.status.not_in(("merged", "cancelled", "failed"))
            plans = conn.execute(
                select(r.c.id, r.c.key, r.c.title, r.c.status, p.c.version, p.c.payload)
                .ext(distinct_on(r.c.key))
                .join(p, (p.c.project_id == r.c.project_id) & (p.c.request_id == r.c.id))
                .where(r.c.project_id == project_id, or_(open_request, r.c.id == request_id))
                .order_by(r.c.key, p.c.version.desc())
            ).all()
            latest = {row.id: row for row in plans}
            own = latest.get(request_id)
            if own is None:
                return Conflicts(planVersion=None, items=())
            edges: dict[str, set[str]] = {}
            for row in conn.execute(
                select(d.c.request_id, d.c.needs_request_id).where(d.c.project_id == project_id)
            ):
                edges.setdefault(row.request_id, set()).add(row.needs_request_id)
            own_reach = _reachable(request_id, edges)
            own_paths = _paths(own.payload)
            own_classes = _classes(own_paths)
            items = []
            for row in latest.values():
                if row.id == request_id:
                    continue
                paths = _paths(row.payload)
                pairs, count = overlap(own_paths, paths)
                classes = tuple(sorted(own_classes & _classes(paths)))
                if not count and not classes:
                    continue
                dependency = (
                    "other"
                    if row.id in own_reach
                    else "this"
                    if request_id in _reachable(row.id, edges)
                    else None
                )
                items.append(
                    Conflict(
                        id=row.id,
                        key=row.key,
                        title=row.title,
                        status=row.status,
                        planVersion=row.version,
                        files=pairs,
                        filesCount=count,
                        shared=classes,
                        dependsOn=dependency,
                    )
                )
            return Conflicts(planVersion=own.version, items=tuple(items))
