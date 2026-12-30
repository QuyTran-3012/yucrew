"""Dựng nhãn và liên kết từ các nguồn đã kiểm quyền."""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING, Literal
from urllib.parse import quote

from sqlalchemy import Connection, String, cast, select

from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t

if TYPE_CHECKING:
    from aegisflow.ask_manager.sources import Source

Kind = Literal[
    "request",
    "stage_run",
    "attempt",
    "artifact",
    "decision",
    "audit",
    "incident",
    "knowledge",
    "agent_version",
    "evaluation",
    "document",
    "project_figures",
    "system_figures",
]


class Label(Contract):
    kind: Kind
    project_id: str | None
    source_id: str
    request_key: str | None = None
    run_no: int | None = None
    title: str | None = None
    route: str | None


def _q(value: str) -> str:
    return quote(value, safe="")


def _request_route(key: str, project_id: str) -> str:
    return f"/requests/{_q(key)}?project={_q(project_id)}"


def _run_route(key: str, project_id: str) -> str:
    return f"/runs/{_q(key)}?project={_q(project_id)}"


def label(conn: Connection, sources: tuple[Source, ...]) -> tuple[Label, ...]:
    """Mỗi loại nguồn có một truy vấn; mọi đường dẫn do server dựng."""
    groups: dict[str, list[Source]] = defaultdict(list)
    for source in sources:
        # Loại toàn cục không bao giờ gắn project; số liệu project phải trỏ đúng chính nó.
        if source.kind in ("incident", "agent_version") and source.project_id is not None:
            continue
        if source.kind == "project_figures" and source.project_id != source.source_id:
            continue
        groups[source.kind].append(source)
    result: list[Label] = []

    request_sources = groups.get("request", [])
    request_ids = tuple(s.source_id for s in request_sources if "\x00" not in s.source_id)
    request_rows = (
        conn.execute(
            select(t.request.c.id, t.request.c.project_id, t.request.c.key, t.request.c.title).where(
                t.request.c.id.in_(request_ids)
            )
        )
        if request_ids
        else ()
    )
    request_by_id = {(row.id, row.project_id): row for row in request_rows}

    def add_request(source: Source, row, route: str | None = None, run_no: int | None = None) -> None:
        result.append(
            Label(
                kind=source.kind,
                project_id=source.project_id,
                source_id=source.source_id,
                request_key=row.key,
                run_no=run_no,
                title=row.title,
                route=route or _request_route(row.key, row.project_id),
            )
        )

    for source in request_sources:
        row = request_by_id.get((source.source_id, source.project_id))
        if row is not None:
            add_request(source, row)

    run_sources = groups.get("stage_run", [])
    run_ids = tuple(s.source_id for s in run_sources if "\x00" not in s.source_id)
    run_rows = (
        conn.execute(
            select(
                t.stage_run.c.id,
                t.stage_run.c.project_id,
                t.stage_run.c.run_no,
                t.request.c.key,
                t.request.c.title,
            )
            .join(
                t.request,
                (t.request.c.id == t.stage_run.c.request_id)
                & (t.request.c.project_id == t.stage_run.c.project_id),
            )
            .where(t.stage_run.c.id.in_(run_ids))
        )
        if run_ids
        else ()
    )
    run_by_id = {(row.id, row.project_id): row for row in run_rows}
    for source in run_sources:
        row = run_by_id.get((source.source_id, source.project_id))
        if row is not None:
            add_request(source, row, _run_route(row.key, row.project_id), row.run_no)

    for kind, table in (("attempt", t.attempt), ("artifact", t.artifact)):
        item_sources = groups.get(kind, [])
        item_ids = tuple(s.source_id for s in item_sources if "\x00" not in s.source_id)
        item_rows = (
            conn.execute(
                select(
                    table.c.id,
                    table.c.project_id,
                    (table.c.id if kind == "attempt" else table.c.attempt_id).label("attempt_id"),
                    t.stage_run.c.run_no,
                    t.request.c.key,
                    t.request.c.title,
                )
                .join(
                    t.stage_run,
                    (table.c.stage_run_id == t.stage_run.c.id)
                    & (table.c.project_id == t.stage_run.c.project_id),
                )
                .join(
                    t.request,
                    (t.stage_run.c.request_id == t.request.c.id)
                    & (t.stage_run.c.project_id == t.request.c.project_id),
                )
                .where(table.c.id.in_(item_ids))
            )
            if item_ids
            else ()
        )
        item_by_id = {(row.id, row.project_id): row for row in item_rows}
        for source in item_sources:
            row = item_by_id.get((source.source_id, source.project_id))
            if row is not None:
                attempt = f"&attemptId={_q(row.attempt_id)}" if row.attempt_id else ""
                add_request(source, row, _run_route(row.key, row.project_id) + attempt, row.run_no)

    decision_sources = groups.get("decision", [])
    decision_ids = tuple(s.source_id for s in decision_sources if "\x00" not in s.source_id)
    decision_rows = (
        conn.execute(
            select(
                t.manager_decision.c.id, t.manager_decision.c.project_id, t.request.c.key, t.request.c.title
            )
            .join(
                t.request,
                (t.request.c.id == t.manager_decision.c.request_id)
                & (t.request.c.project_id == t.manager_decision.c.project_id),
            )
            .where(t.manager_decision.c.id.in_(decision_ids))
        )
        if decision_ids
        else ()
    )
    decision_by_id = {(row.id, row.project_id): row for row in decision_rows}
    for source in decision_sources:
        row = decision_by_id.get((source.source_id, source.project_id))
        if row is not None:
            add_request(source, row)

    audit_sources = groups.get("audit", [])
    audit_ids = tuple(s.source_id for s in audit_sources if "\x00" not in s.source_id)
    audit_rows = (
        conn.execute(
            select(t.audit_log.c.id, t.audit_log.c.project_id).where(
                cast(t.audit_log.c.id, String).in_(audit_ids)
            )
        )
        if audit_ids
        else ()
    )
    audit_by_id = {(str(row.id), row.project_id) for row in audit_rows}
    for source in audit_sources:
        if (source.source_id, source.project_id) in audit_by_id:
            project = f"?project={_q(source.project_id)}" if source.project_id else ""
            result.append(
                Label(
                    kind=source.kind,
                    project_id=source.project_id,
                    source_id=source.source_id,
                    route=f"/admin/audit{project}",
                )
            )

    incident_sources = groups.get("incident", [])
    incident_ids = tuple(s.source_id for s in incident_sources if "\x00" not in s.source_id)
    incident_rows = (
        conn.execute(select(t.incident.c.id, t.incident.c.subject).where(t.incident.c.id.in_(incident_ids)))
        if incident_ids
        else ()
    )
    incident_by_id = {row.id: row for row in incident_rows}
    for source in incident_sources:
        row = incident_by_id.get(source.source_id)
        if row is not None:
            result.append(
                Label(
                    kind=source.kind,
                    project_id=None,
                    source_id=source.source_id,
                    title=row.subject,
                    route="/manager",
                )
            )

    knowledge_sources = groups.get("knowledge", [])
    knowledge_ids = tuple(s.source_id for s in knowledge_sources if "\x00" not in s.source_id)
    knowledge_rows = (
        conn.execute(
            select(
                t.knowledge_version.c.id,
                t.knowledge_version.c.source_id,
                t.knowledge_version.c.title,
                t.knowledge_source.c.project_id,
            )
            .join(t.knowledge_source, t.knowledge_source.c.id == t.knowledge_version.c.source_id)
            .where(t.knowledge_version.c.id.in_(knowledge_ids))
        )
        if knowledge_ids
        else ()
    )
    knowledge_by_id = {(row.id, row.project_id): row for row in knowledge_rows}
    for source in knowledge_sources:
        row = knowledge_by_id.get((source.source_id, source.project_id))
        if row is not None:
            scope = f"project&project={_q(source.project_id)}" if source.project_id else "shared"
            result.append(
                Label(
                    kind=source.kind,
                    project_id=source.project_id,
                    source_id=source.source_id,
                    title=row.title,
                    route=f"/knowledge?source={_q(row.source_id)}&scope={scope}",
                )
            )

    agent_sources = groups.get("agent_version", [])
    agent_ids = tuple(s.source_id for s in agent_sources if "\x00" not in s.source_id)
    agent_rows = (
        conn.execute(select(t.agent_snapshot.c.version).where(t.agent_snapshot.c.version.in_(agent_ids)))
        if agent_ids
        else ()
    )
    agent_by_id = {row.version: row for row in agent_rows}
    for source in agent_sources:
        row = agent_by_id.get(source.source_id)
        if row is not None:
            result.append(
                Label(
                    kind=source.kind,
                    project_id=None,
                    source_id=source.source_id,
                    route="/workspace/agents?tab=history",
                )
            )

    evaluation_sources = groups.get("evaluation", [])
    evaluation_ids = tuple(s.source_id for s in evaluation_sources if "\x00" not in s.source_id)
    evaluation_rows = (
        conn.execute(
            select(
                t.evaluation_run.c.id,
                t.evaluation_run.c.project_id,
                t.evaluation_run.c.case_id,
                t.evaluation_run.c.case_version,
            ).where(t.evaluation_run.c.id.in_(evaluation_ids))
        )
        if evaluation_ids
        else ()
    )
    evaluation_by_id = {(row.id, row.project_id): row for row in evaluation_rows}
    for source in evaluation_sources:
        row = evaluation_by_id.get((source.source_id, source.project_id))
        if row is not None:
            result.append(
                Label(
                    kind=source.kind,
                    project_id=source.project_id,
                    source_id=source.source_id,
                    title=row.case_id,
                    route=f"/evaluations?tab=cases&case={_q(row.case_id)}&version={_q(row.case_version)}",
                )
            )

    project_sources = groups.get("project_figures", [])
    project_ids = tuple(s.source_id for s in project_sources if "\x00" not in s.source_id)
    project_rows = (
        conn.execute(select(t.project.c.id, t.project.c.name).where(t.project.c.id.in_(project_ids)))
        if project_ids
        else ()
    )
    project_by_id = {row.id: row for row in project_rows}
    for source in project_sources:
        row = project_by_id.get(source.source_id)
        if row is not None:
            result.append(
                Label(
                    kind=source.kind,
                    project_id=source.source_id,
                    source_id=source.source_id,
                    title=row.name,
                    route=f"/fleet?project={_q(source.source_id)}",
                )
            )

    for source in groups.get("system_figures", []):
        if source.project_id is None and "\x00" not in source.source_id:
            result.append(
                Label(kind=source.kind, project_id=None, source_id=source.source_id, route="/manager")
            )
    for source in groups.get("document", []):
        if "\x00" not in source.source_id:
            result.append(
                Label(kind=source.kind, project_id=source.project_id, source_id=source.source_id, route=None)
            )

    return tuple(sorted(result, key=lambda item: (item.kind, item.project_id or "", item.source_id)))
