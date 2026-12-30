"""Đề xuất Registry, giữ phạm vi nguồn khi tạo nháp."""

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import Field, ValidationError
from sqlalchemy import Connection, func, insert, select, text, update

from aegisflow.api.agent_drafts import (
    _installed,
    _missing,
    _owner,
    create_in_transaction,
)
from aegisflow.api.agent_drafts import _visible as draft_visible
from aegisflow.api.budget_policy import _context
from aegisflow.api.commands import Conflict, Recorded, _fingerprint, check_version, run_command
from aegisflow.api.errors import ApiError
from aegisflow.api.paging import page
from aegisflow.api.security import require_actor, writer
from aegisflow.api.sessions import Actor
from aegisflow.context import agent_versions as av
from aegisflow.context.agent_bundle import AgentVersionError
from aegisflow.context.agent_proposals import evidence_query, evidence_state, suggestion_changes
from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.evaluation import pointer

router = APIRouter(prefix="/api/v1/agent-registry/suggestions")


class SuggestionRevision(Contract):
    revision: int = Field(strict=True, ge=1)


class SuggestionEvidence(Contract):
    kind: str
    id: str
    time: datetime


class SuggestionView(Contract):
    id: str
    revision: int
    etag: str
    stage: str | None
    role: str
    item: str
    change: dict[str, Any]
    reason: str | None
    state: str
    rejectCode: str | None
    projectName: str | None
    evidence: tuple[SuggestionEvidence, ...]
    evidenceCount: int
    draftId: str | None


class SuggestionPage(Contract):
    items: tuple[SuggestionView, ...]
    nextCursor: str | None


def _visible(actor: Actor):
    p, m, source = t.agent_proposal.c, t.project_member.c, t.agent_proposal_evidence.c
    unreadable = (
        select(source.proposal_id)
        .where(
            source.proposal_id == p.id,
            ~select(m.project_id).where(m.project_id == source.project_id, m.actor_id == actor.id).exists(),
        )
        .exists()
    )
    return (
        (
            p.project_id.is_(None)
            | select(m.project_id).where(m.project_id == p.project_id, m.actor_id == actor.id).exists()
        )
        & (p.item.not_in(("prompt", "skills")) | ~unreadable)
        & (p.role != "")
        & (p.item != "")
    )


def _etag(row: Any, count: int) -> str:
    # Chứng cứ mới làm mất hiệu lực tab cũ mà GET không cần ghi revision.
    return etag_of(f"agent-suggestion:{row.id}:{count}", row.revision)


def _members(conn: Connection, actor: Actor, *, lock: bool = False) -> set[str]:
    query = select(t.project_member.c.project_id).where(t.project_member.c.actor_id == actor.id)
    if lock:
        query = query.order_by(t.project_member.c.project_id).with_for_update(read=True)
    return set(conn.scalars(query))


@router.get("", response_model=SuggestionPage)
def suggestions(
    http: Request,
    actor: Annotated[Actor, Depends(require_actor)],
    stage: str | None = None,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    _owner(actor)
    p = t.agent_proposal
    query = (
        select(p, t.project.c.name.label("project_name"))
        .outerjoin(t.project, t.project.c.id == p.c.project_id)
        .where(_visible(actor))
    )
    if stage is not None:
        query = query.where(p.c.stage_id == stage)
    with http.app.state.engine.connect() as conn:
        rows, following = page(conn, query, p.c.created_at, p.c.id, cursor=cursor, limit=limit)
        members = _members(conn, actor)
        evidence: dict[str, list[Any]] = {}
        for source in conn.execute(
            evidence_query()
            .where(t.agent_proposal_evidence.c.proposal_id.in_([r.id for r in rows]))
            .order_by(t.agent_proposal_evidence.c.source_id)
        ):
            evidence.setdefault(source.proposal_id, []).append(source)
        items = []
        for row in rows:
            sources = evidence.get(row.id, [])
            items.append(
                {
                    "id": row.id,
                    "revision": row.revision,
                    "etag": _etag(row, len(sources)),
                    "stage": row.stage_id,
                    "role": row.role,
                    "item": row.item,
                    "change": {} if row.reject_code == "secret" else row.change,
                    "reason": None if row.reject_code == "secret" else row.reason or None,
                    "state": evidence_state(row, len(sources)),
                    "rejectCode": row.reject_code,
                    "projectName": row.project_name,
                    "draftId": row.draft_id,
                    "evidenceCount": len(sources),
                    "evidence": tuple(
                        {"kind": s.kind, "id": s.source_id, "time": s.time}
                        for s in sources
                        if s.project_id in members
                    ),
                }
            )
    return {"items": tuple(items), "nextCursor": following}


def _command(action: str, identifier: str, body: SuggestionRevision, http: Request, actor: Actor) -> Response:
    _owner(actor)
    ctx = _context(None, http, actor)
    installed = _installed(http)
    with http.app.state.engine.connect() as conn:
        base = av.effective(conn, installed)
        try:
            loaded = av.load(conn, base) if action == "draft" else None
        except AgentVersionError as error:
            raise ApiError(409, error.code, "Agent snapshot is unavailable") from None
    fingerprint = _fingerprint(f"{action}:{identifier}", body, ctx.if_match)

    def visible(conn: Connection):
        members = _members(conn, actor, lock=True)
        row = conn.execute(
            select(t.agent_proposal).where(t.agent_proposal.c.id == identifier, _visible(actor))
        ).first()
        if row is None or (row.project_id is not None and row.project_id not in members):
            raise _missing()
        return row, members

    def replay(conn: Connection):
        visible(conn)
        detail = conn.scalar(
            select(t.audit_log.c.detail).where(
                t.audit_log.c.actor_id == actor.id,
                t.audit_log.c.action == "agent_suggestion.command",
                t.audit_log.c.detail["key"].astext == ctx.idempotency_key,
            )
        )
        if detail is None:
            return None
        if detail.get("draftId") and not conn.scalar(
            select(t.agent_draft.c.id).where(t.agent_draft.c.id == detail["draftId"], draft_visible(actor))
        ):
            raise _missing()
        if detail["fingerprint"] != fingerprint:
            return Conflict("idempotency_conflict")
        return Recorded(detail["value"])

    def handle(conn: Connection):
        pointer.lock_latest(conn)
        conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": 485901231})
        row, members = visible(conn)
        conn.execute(
            select(t.agent_proposal.c.id).where(t.agent_proposal.c.id == identifier).with_for_update()
        )
        sources = tuple(
            conn.execute(evidence_query().where(t.agent_proposal_evidence.c.proposal_id == identifier))
        )
        count = len(sources)
        stored = conn.scalar(
            select(func.count())
            .select_from(t.agent_proposal_evidence)
            .where(t.agent_proposal_evidence.c.proposal_id == identifier)
        )
        shared_numbers = (
            row.project_id is None
            and row.item not in ("prompt", "skills")
            and all(s.kind == "statistics" for s in sources)
        )
        unavailable = (
            not sources
            or count != stored
            or (not shared_numbers and any(s.project_id not in members for s in sources))
        )
        if action == "draft" and row.state not in ("rejected", "stale", "drafted", "dismissed"):
            if unavailable:
                return Conflict("evidence_unavailable")
        problem = check_version(
            f"agent-suggestion:{row.id}:{count}",
            row.revision,
            if_match=ctx.if_match,
            seen_revision=body.revision,
        )
        if problem is not None:
            return problem
        state = evidence_state(row, count)
        if state != "open":
            return Conflict("suggestion_" + state)
        draft_id = None
        if action == "draft":
            if row.reject_code is not None:
                return Conflict("suggestion_rejected")
            if unavailable:
                return Conflict("evidence_unavailable")
            if row.project_id is not None and any(s.project_id != row.project_id for s in sources):
                return Conflict("evidence_unavailable")
            if base != av.effective(conn, installed) or row.subject_version != base:
                return Conflict("suggestion_stale")
            try:
                stage_id, changes = suggestion_changes(row, loaded)
            except (ValueError, KeyError, TypeError, ValidationError, AgentVersionError):
                return Conflict("suggestion_invalid")
            created = create_in_transaction(
                conn, http, actor, stage_id, changes, base, () if shared_numbers else sources
            )
            if isinstance(created, Conflict):
                return created
            draft_id = created
        conn.execute(
            update(t.agent_proposal)
            .where(t.agent_proposal.c.id == identifier)
            .values(
                state="drafted" if action == "draft" else "dismissed",
                draft_id=draft_id,
                dismissed_evidence_count=count if action == "dismiss" else row.dismissed_evidence_count,
                revision=row.revision + 1,
                updated_at=text("now()"),
            )
        )
        value = {"id": draft_id or identifier, "revision": 1 if draft_id else row.revision + 1}
        conn.execute(
            insert(t.audit_log).values(
                actor_id=actor.id,
                action="agent_suggestion.command",
                detail={
                    "key": ctx.idempotency_key,
                    "fingerprint": fingerprint,
                    "id": identifier,
                    "draftId": draft_id,
                    "value": value,
                    "action": action,
                },
            )
        )
        return Recorded(value)

    return run_command(ctx, "agent-suggestion", identifier, body, handle, replay=replay)


@router.post("/{identifier}/draft")
def draft(
    identifier: str, body: SuggestionRevision, http: Request, actor: Annotated[Actor, Depends(writer)]
) -> Response:
    return _command("draft", identifier, body, http, actor)


@router.post("/{identifier}/dismiss")
def dismiss(
    identifier: str, body: SuggestionRevision, http: Request, actor: Annotated[Actor, Depends(writer)]
) -> Response:
    return _command("dismiss", identifier, body, http, actor)
