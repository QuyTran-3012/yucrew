"""Nhật ký kiểm toán theo project và toàn hệ thống."""

import json
import re
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import String, cast, func, literal, select, tuple_, union_all

from aegisflow.api.decisions import missing
from aegisflow.api.errors import ApiError
from aegisflow.api.lists import _check_paging
from aegisflow.api.paging import decode_cursor, encode_cursor
from aegisflow.api.security import require_actor, require_project
from aegisflow.api.sessions import Actor
from aegisflow.api.views import View
from aegisflow.db import tables as t
from aegisflow.orchestration.attempts import _LIMITS

router = APIRouter()
_NUMERIC = {
    "audit_log": frozenset(
        (
            "revision",
            "before",
            "after",
            "spent",
            "held",
            "images",
            "sessions_revoked",
            "alertPercentBefore",
            "alertPercentAfter",
        )
    ),
    "event": frozenset(
        (
            "revision",
            "before",
            "after",
            "spent",
            "held",
            "alertPercentBefore",
            "alertPercentAfter",
            "oldTokens",
            "newTokens",
            "oldMinutes",
            "newMinutes",
        )
    ),
}


class AuditActor(View):
    kind: str
    id: str | None


class AuditItem(View):
    source: str
    id: str
    at: datetime
    actor: AuditActor
    action: str
    requestId: str | None
    requestKey: str | None
    target: str | None
    detail: dict[str, Any]
    detailOmitted: bool


class AuditPage(View):
    items: tuple[AuditItem, ...]
    nextCursor: str | None


def _cursor(cursor: str | None):
    if cursor is None:
        return None
    try:
        at, value = decode_cursor(cursor)
        stamp = datetime.fromisoformat(at)
        source, row_id = json.loads(value)
        if (
            stamp.utcoffset() is None
            or source not in ("audit_log", "manager_decision", "approval", "event")
            or not isinstance(row_id, str)
            or not row_id
            or "\x00" in row_id
        ):
            raise ValueError
        return stamp, source, row_id
    except (ValueError, TypeError, json.JSONDecodeError):
        raise ApiError(422, "invalid_cursor", "The cursor is not valid") from None


def _query(project_id: str | None, source: str | None, request_id: str | None, key, limit: int):
    a, m, p, e = t.audit_log, t.manager_decision, t.approval, t.event
    branches = [
        (
            "audit_log",
            a,
            a.c.at,
            a.c.id,
            a.c.actor_id,
            a.c.action,
            literal(None, String),
            literal(None, String),
            a.c.detail,
        ),
        (
            "manager_decision",
            m,
            m.c.at,
            m.c.id,
            literal(None, String),
            m.c.action,
            m.c.request_id,
            m.c.stage_run_id,
            func.jsonb_build_object("before", m.c.before, "after", m.c.after, "rule", m.c.rule),
        ),
        (
            "approval",
            p,
            p.c.decided_at,
            p.c.id,
            p.c.actor_id,
            p.c.decision,
            p.c.request_id,
            p.c.gate_run_id,
            func.jsonb_build_object(
                "digest",
                p.c.digest,
                "evidence_digest",
                p.c.evidence_digest,
                "comment",
                p.c.comment,
                "gate",
                p.c.gate,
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
            literal(None, String),
            e.c.payload,
        ),
    ]
    statements = []
    for name, table, at, row_id, actor_id, action, req, target, detail in branches:
        if (project_id is None and name != "audit_log") or (source is not None and name != source):
            continue
        name_col = literal(name)
        id_col = cast(row_id, String)
        statement = select(
            name_col.label("source"),
            id_col.label("id"),
            at.label("at"),
            actor_id.label("actor_id"),
            action.label("action"),
            req.label("request_id"),
            target.label("target"),
            detail.label("detail"),
        ).where(table.c.project_id.is_(None) if project_id is None else table.c.project_id == project_id)
        if name == "event":
            statement = statement.where(e.c.actor_id.is_not(None))
        if request_id is not None:
            statement = statement.where(req == request_id)
        if key is not None:
            statement = statement.where(tuple_(at, name_col, id_col) < key)
        statements.append(statement.order_by(at.desc(), id_col.desc()).limit(limit + 1).subquery())
    if not statements:
        return None
    combined = union_all(*(select(s) for s in statements)).subquery()
    return (
        select(combined, t.request.c.key.label("request_key"), t.actor.c.kind.label("actor_kind"))
        .outerjoin(
            t.request, (t.request.c.project_id == project_id) & (t.request.c.id == combined.c.request_id)
        )
        .outerjoin(t.actor, t.actor.c.id == combined.c.actor_id)
        .order_by(combined.c.at.desc(), combined.c.source.desc(), combined.c.id.desc())
        .limit(limit + 1)
    )


def safe_detail(source: str, raw: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    allowed: dict[str, Any] = {}
    omitted = False
    for field, value in raw.items():
        if value is None:
            if (
                field in _NUMERIC.get(source, ())
                or (source == "manager_decision" and field in ("before", "after", "rule"))
                or (source == "approval" and field in ("digest", "evidence_digest", "gate"))
            ):
                allowed[field] = None
            elif not (source == "approval" and field == "comment"):
                omitted = True
            continue
        if source == "manager_decision" and field in ("before", "after") and isinstance(value, dict):
            safe = {
                k: v
                for k, v in value.items()
                if k in ("extra_attempts", "grant_ordinal") and isinstance(v, int) and not isinstance(v, bool)
            }
            allowed[field] = safe
            omitted |= len(safe) != len(value)
        elif (
            source in ("approval", "audit_log")
            and field in ("digest", "evidence_digest")
            and isinstance(value, str)
            and re.fullmatch(r"[a-f0-9]{64}", value)
        ):
            allowed[field] = value
        elif (
            source == "manager_decision"
            and field == "rule"
            and value in {f"extra_attempt.{cause}" for cause in (*_LIMITS, "owner", "not_retryable")}
        ):
            allowed[field] = value
        elif source == "approval" and field == "gate" and value in ("plan", "design", "pr"):
            allowed[field] = value
        elif (
            source in _NUMERIC
            and field in _NUMERIC[source]
            and isinstance(value, int)
            and not isinstance(value, bool)
        ):
            allowed[field] = value
        else:
            omitted = True
    return allowed, omitted


def _list(
    http: Request,
    project_id: str | None,
    cursor: str | None,
    limit: int,
    source: str | None,
    request_id: str | None,
) -> AuditPage:
    _check_paging(limit, None)
    key = _cursor(cursor)
    if source is not None and source not in ("audit_log", "manager_decision", "approval", "event"):
        raise ApiError(422, "invalid_source", "The source is not valid")
    if request_id is not None and "\x00" in request_id:
        raise missing()
    query = _query(project_id, source, request_id, key, limit)
    with http.app.state.engine.connect() as conn:
        rows = list(conn.execute(query).mappings()) if query is not None else []
    more = len(rows) > limit
    rows = rows[:limit]
    items = []
    for row in rows:
        raw = row["detail"] if isinstance(row["detail"], dict) else {}
        allowed, omitted = safe_detail(row["source"], raw)
        items.append(
            AuditItem(
                source=row["source"],
                id=row["id"],
                at=row["at"],
                actor=AuditActor(kind=row["actor_kind"] or "system", id=row["actor_id"]),
                action=row["action"],
                requestId=row["request_id"],
                requestKey=row["request_key"],
                target=row["target"],
                detail=allowed,
                detailOmitted=omitted,
            )
        )
    next_cursor = (
        encode_cursor(rows[-1]["at"], json.dumps([rows[-1]["source"], rows[-1]["id"]], separators=(",", ":")))
        if more
        else None
    )
    return AuditPage(items=tuple(items), nextCursor=next_cursor)


@router.get("/api/v1/projects/{project_id}/audit")
def project_audit(
    project_id: str,
    http: Request,
    actor: Annotated[Actor, Depends(require_actor)],
    cursor: str | None = None,
    limit: int = 50,
    source: str | None = None,
    requestId: str | None = None,
) -> AuditPage:
    with http.app.state.engine.connect() as conn:
        require_project(actor, project_id, conn)
    return _list(http, project_id, cursor, limit, source, requestId)


@router.get("/api/v1/audit")
def global_audit(
    http: Request,
    actor: Annotated[Actor, Depends(require_actor)],
    cursor: str | None = None,
    limit: int = 50,
    source: str | None = None,
    requestId: str | None = None,
) -> AuditPage:
    if actor.kind != "owner":
        raise missing()
    return _list(http, None, cursor, limit, source, requestId)
