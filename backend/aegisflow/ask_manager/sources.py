"""Kiểm tra nguồn trước khi sử dụng lại."""

from __future__ import annotations

from collections import defaultdict

from sqlalchemy import Connection, String, cast, select

from aegisflow.api.errors import ApiError
from aegisflow.ask_manager.access import resolve
from aegisflow.ask_manager.labels import Kind
from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t
from aegisflow.knowledge.served import served_digests


class Source(Contract):
    kind: Kind
    project_id: str | None
    source_id: str
    version: str | None = None
    digest: str | None = None

    def sort_key(self) -> tuple[str, ...]:
        return (self.kind, self.project_id or "", self.source_id, self.version or "", self.digest or "")

    def __lt__(self, other: Source) -> bool:
        return self.sort_key() < other.sort_key()


def unavailable(conn: Connection, scope_actor_id: str, sources: tuple[Source, ...]) -> tuple[Source, ...]:
    try:
        scope = resolve(conn, scope_actor_id, None)
    except ApiError:
        return tuple(sorted(sources))
    groups: dict[str, list[Source]] = defaultdict(list)
    for item in sources:
        groups[item.kind].append(item)
    available: set[Source] = set()
    tables = {
        "request": t.request,
        "stage_run": t.stage_run,
        "attempt": t.attempt,
        "decision": t.manager_decision,
        "audit": t.audit_log,
        "evaluation": t.evaluation_run,
        "incident": t.incident,
        "agent_version": t.agent_snapshot,
        "project_figures": t.project,
    }
    for kind, group in groups.items():
        valid = [
            s
            for s in group
            if all(
                "\x00" not in x for x in (s.source_id, s.project_id or "", s.version or "", s.digest or "")
            )
        ]
        ids = tuple(s.source_id for s in valid)
        if not ids:
            continue
        if kind == "document":
            rows = conn.execute(
                select(
                    t.ask_library.c.id,
                    t.ask_library.c.project_id,
                    t.ask_library.c.digest,
                    t.ask_library.c.kind,
                ).where(t.ask_library.c.id.in_(ids), t.ask_library.c.withdrawn_at.is_(None))
            )
            live = {(r.id, r.project_id, r.digest): r.kind for r in rows}
            available.update(
                s
                for s in valid
                if s.digest is not None
                and (s.source_id, s.project_id, s.digest) in live
                and (
                    s.project_id in scope.project_ids
                    if s.project_id is not None
                    else scope.is_owner or live[(s.source_id, s.project_id, s.digest)] == "document"
                )
            )
        elif kind == "system_figures":
            available.update(s for s in valid if scope.is_owner and s.project_id is None)
        elif kind == "knowledge":
            live = served_digests(conn, ids)
            available.update(
                s
                for s in valid
                if s.source_id in live
                and live[s.source_id] == (s.project_id, s.digest)
                and (s.project_id is None or s.project_id in scope.project_ids)
            )
        elif kind == "artifact":
            rows = conn.execute(
                select(t.artifact.c.id, t.artifact.c.project_id, t.artifact.c.sha256)
                .join(
                    t.stage_run,
                    (t.artifact.c.stage_run_id == t.stage_run.c.id)
                    & (t.artifact.c.project_id == t.stage_run.c.project_id),
                )
                .where(
                    t.artifact.c.id.in_(ids),
                    # Loại lưu dạng file không bao giờ có `content`; loại chữ mất `content` là đã bị gỡ.
                    t.artifact.c.content.is_not(None)
                    | (t.artifact.c.media_type == "application/octet-stream"),
                    t.stage_run.c.reason.is_distinct_from("superseded"),
                )
            )
            live_artifacts = {(r.id, r.project_id, r.sha256) for r in rows}
            available.update(
                s
                for s in valid
                if s.project_id in scope.project_ids
                and (s.source_id, s.project_id, s.digest) in live_artifacts
            )
        elif kind in tables:
            table = tables[kind]
            id_col = table.c.version if kind == "agent_version" else table.c.id
            project_col = (
                table.c.id
                if kind == "project_figures"
                else table.c.project_id
                if "project_id" in table.c
                else None
            )
            id_filter = cast(id_col, String).in_(ids) if kind == "audit" else id_col.in_(ids)
            if project_col is not None:
                rows = conn.execute(select(id_col, project_col).where(id_filter))
                live = {(str(row[0]), row[1]) for row in rows}
            else:
                live = {(str(row[0]), None) for row in conn.execute(select(id_col).where(id_filter))}
            for s in valid:
                if (s.source_id, s.project_id) not in live:
                    continue
                if kind in ("agent_version", "evaluation", "incident") and not scope.is_owner:
                    continue
                if s.project_id is not None and s.project_id not in scope.project_ids:
                    continue
                if s.project_id is None and not scope.is_owner:
                    continue
                available.add(s)
    return tuple(sorted(s for s in sources if s not in available))
