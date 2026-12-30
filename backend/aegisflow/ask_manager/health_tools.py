"""Tình trạng Manager trong phạm vi được cấp."""

import json
from datetime import UTC, datetime
from types import SimpleNamespace

from sqlalchemy import Connection, select

from aegisflow.api.errors import ApiError
from aegisflow.api.sessions import Actor
from aegisflow.api.system_health import health_groups
from aegisflow.ask_manager.access import Scope
from aegisflow.ask_manager.sources import Source
from aegisflow.ask_manager.tool_types import MAX_ROWS, ToolResult
from aegisflow.context.projection import mask_secrets
from aegisflow.db import tables as t


def system_status(conn: Connection, scope: Scope, state, now: datetime | None = None) -> ToolResult:
    now = now or datetime.now(UTC)
    if not scope.project_ids and not scope.is_owner:
        raise ApiError(404, "not_found", "Not found")
    names = dict(
        conn.execute(
            select(t.project.c.id, t.project.c.name).where(t.project.c.id.in_(scope.project_ids))
        ).all()
    )
    http = SimpleNamespace(app=SimpleNamespace(state=state))
    actor = Actor(id=scope.actor_id, kind="owner" if scope.is_owner else "manager")
    groups = health_groups(conn, http, actor, scope.project_ids, now)
    groups = tuple(g for g in groups if scope.is_owner or g.scope == "projects")

    def clean(value: str) -> str:
        return mask_secrets(value.encode()).decode("utf-8", "replace")

    rows = []
    for group in groups[:MAX_ROWS]:
        params = {
            key: names.get(value)
            if key == "projectId" and isinstance(value, str)
            else value.isoformat()
            if isinstance(value, datetime)
            else value
            for key, value in group.params.items()
        }
        details = json.dumps(params, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        rows.append(
            tuple(
                clean(value)
                for value in (
                    group.id,
                    group.scope,
                    group.state,
                    group.reasonCode,
                    details,
                    group.checkedAt.isoformat(),
                )
            )
        )
    sources = tuple(Source(kind="project_figures", project_id=p, source_id=p) for p in scope.project_ids)
    if scope.is_owner:
        sources += (Source(kind="system_figures", project_id=None, source_id="health"),)
    return ToolResult(
        name="system_status",
        columns=("group", "scope", "state", "reason", "details", "checked_at"),
        rows=tuple(rows),
        more=len(groups) > MAX_ROWS,
        sources=sources,
        as_of=now,
    )
