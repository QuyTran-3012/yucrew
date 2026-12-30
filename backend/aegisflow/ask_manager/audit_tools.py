"""Tìm nhật ký trong phạm vi được cấp."""

import json
from datetime import UTC, datetime, timedelta

from sqlalchemy import Connection, String, and_, cast, func, literal, or_, select, union_all

from aegisflow.api.audit import _NUMERIC, safe_detail
from aegisflow.ask_manager.access import Scope
from aegisflow.ask_manager.labels import Kind
from aegisflow.ask_manager.request_tools import Days, Short, _masked
from aegisflow.ask_manager.sources import Source
from aegisflow.ask_manager.tool_types import MAX_ROWS, ToolResult
from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t


class SearchAuditArgs(Contract):
    days: Days = 7
    action: Short | None = None
    key: Short | None = None
    project_id: Short | None = None


def search_audit(
    conn: Connection, scope: Scope, args: SearchAuditArgs, now: datetime | None = None
) -> ToolResult:
    now = now or datetime.now(UTC)
    a, d, p, e, r = t.audit_log, t.manager_decision, t.approval, t.event, t.request
    branches = []
    for name, table, stamp, row_id, actor, action, request_id, detail in (
        (
            "audit_log",
            a,
            a.c.at,
            a.c.id,
            a.c.actor_id,
            a.c.action,
            literal(None, String),
            func.jsonb_build_object(
                *sum(
                    (
                        [literal(k), a.c.detail[k]]
                        for k in sorted(_NUMERIC["audit_log"] | {"digest", "evidence_digest"})
                    ),
                    [],
                )
            ),
        ),
        (
            "manager_decision",
            d,
            d.c.at,
            d.c.id,
            literal(None, String),
            d.c.action,
            d.c.request_id,
            func.jsonb_build_object(
                "before",
                func.jsonb_build_object(
                    "extra_attempts",
                    d.c.before["extra_attempts"],
                    "grant_ordinal",
                    d.c.before["grant_ordinal"],
                ),
                "after",
                func.jsonb_build_object(
                    "extra_attempts", d.c.after["extra_attempts"], "grant_ordinal", d.c.after["grant_ordinal"]
                ),
                "rule",
                d.c.rule,
            ),
        ),
        (
            "approval",
            p,
            p.c.decided_at,
            p.c.id,
            p.c.actor_id,
            p.c.decision,
            p.c.request_id,
            func.jsonb_build_object(
                "digest", p.c.digest, "evidence_digest", p.c.evidence_digest, "gate", p.c.gate
            ),
        ),
        (
            "event",
            e,
            e.c.created_at,
            e.c.stream_seq,
            e.c.actor_id,
            e.c.type,
            e.c.payload["requestId"].astext,
            func.jsonb_build_object(
                *sum(([literal(k), e.c.payload[k]] for k in sorted(_NUMERIC["event"])), [])
            ),
        ),
    ):
        project_filter = table.c.project_id.in_(scope.project_ids)
        if name == "audit_log" and scope.is_owner and scope.project_id is None and args.project_id is None:
            project_filter = or_(project_filter, table.c.project_id.is_(None))
        query = select(
            literal(name).label("source"),
            cast(row_id, String).label("id"),
            table.c.project_id,
            stamp.label("at"),
            actor.label("actor_id"),
            action.label("action"),
            request_id.label("request_id"),
            detail.label("detail"),
        ).where(project_filter, stamp >= now - timedelta(days=args.days), stamp <= now)
        if args.project_id is not None:
            query = query.where(table.c.project_id == args.project_id)
        if args.action is not None:
            query = query.where(action == args.action)
        if name == "event":
            query = query.where(e.c.actor_id.is_not(None))
        branches.append(query)
    combined = union_all(*branches).subquery()
    query = (
        select(
            combined.c.source,
            combined.c.id,
            combined.c.project_id,
            combined.c.at,
            combined.c.action,
            combined.c.request_id,
            combined.c.detail,
            r.c.key,
            t.actor.c.kind,
        )
        .select_from(
            combined.outerjoin(
                r, and_(r.c.project_id == combined.c.project_id, r.c.id == combined.c.request_id)
            ).outerjoin(t.actor, t.actor.c.id == combined.c.actor_id)
        )
        .where(or_(combined.c.source.not_in(("approval", "event")), r.c.id.is_not(None)))
    )
    if args.key is not None:
        query = query.where(r.c.key == args.key)
    records = conn.execute(
        query.order_by(
            combined.c.at.desc(), combined.c.source.desc(), combined.c.id.desc(), combined.c.project_id.desc()
        ).limit(MAX_ROWS + 1)
    ).all()
    rows = []
    sources = []
    for x in records[:MAX_ROWS]:
        detail, _ = safe_detail(x.source, x.detail if isinstance(x.detail, dict) else {})
        # Trường rỗng chỉ có vì câu truy vấn gọi tên nó, không phải do dòng nhật ký ghi.
        detail = {name: value for name, value in detail.items() if value not in (None, {})}
        rows.append(
            (
                x.at.isoformat(),
                x.project_id,
                x.source,
                x.kind or "system",
                _masked(x.action),
                _masked(x.key) if x.key is not None else None,
                json.dumps(detail, separators=(",", ":"), sort_keys=True),
            )
        )
        kinds: dict[str, Kind] = {
            "audit_log": "audit",
            "manager_decision": "decision",
            "approval": "request",
            "event": "request",
        }
        kind = kinds[x.source]
        sources.append(
            Source(kind=kind, project_id=x.project_id, source_id=x.request_id if kind == "request" else x.id)
        )
    return ToolResult(
        name="search_audit",
        columns=("time", "project_id", "source", "actor_kind", "action", "key", "detail"),
        rows=tuple(rows),
        sources=tuple(sources),
        more=len(records) > MAX_ROWS,
        as_of=now,
    )
