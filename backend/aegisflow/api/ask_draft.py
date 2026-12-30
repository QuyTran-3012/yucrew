"""Đưa bản soạn đã lưu vào Registry, giữ nguồn để duyệt chia sẻ."""

import hashlib
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from pydantic import Field, ValidationError
from sqlalchemy import Connection, func, insert, literal, select, text, union

from aegisflow.api.agent_drafts import _installed, _missing, _owner, create_in_transaction
from aegisflow.api.agent_drafts import _visible as draft_visible
from aegisflow.api.budget_policy import _context
from aegisflow.api.commands import Conflict, Recorded, _fingerprint, run_command
from aegisflow.api.secret_filter import find_secrets
from aegisflow.api.security import writer
from aegisflow.api.sessions import Actor
from aegisflow.ask_manager.output import Draft, StoredAnswer
from aegisflow.ask_manager.reading import hidden_questions
from aegisflow.context import agent_versions as av
from aegisflow.contracts.base import Contract, canonical_json
from aegisflow.db import tables as t
from aegisflow.evaluation import pointer

router = APIRouter()


class AskUseDraft(Contract):
    block: int = Field(strict=True, ge=0)


@router.post("/api/v1/ask-manager/questions/{identifier}/draft")
def draft(
    identifier: str, body: AskUseDraft, http: Request, actor: Annotated[Actor, Depends(writer)]
) -> Response:
    _owner(actor)
    ctx = _context(None, http, actor)
    installed = _installed(http)
    fingerprint = _fingerprint(identifier, body, ctx.if_match)
    q, c = t.ask_question, t.ask_conversation

    def visible(conn: Connection):
        row = (
            conn.execute(
                select(q, c.c.screen)
                .join(c, c.c.id == q.c.conversation_id)
                .where(q.c.id == identifier, c.c.actor_id == actor.id, c.c.expires_at > func.now())
            ).first()
            if "\x00" not in identifier
            else None
        )
        if row is None:
            raise _missing()
        return row

    def replay(conn: Connection):
        visible(conn)
        if hidden_questions(conn, actor.id, (identifier,)).get(identifier, True):
            return Conflict("evidence_unavailable")
        detail = conn.scalar(
            select(t.audit_log.c.detail).where(
                t.audit_log.c.actor_id == actor.id,
                t.audit_log.c.action == "ask_draft.command",
                t.audit_log.c.detail["key"].astext == ctx.idempotency_key,
            )
        )
        if detail is None:
            return None
        if detail["fingerprint"] != fingerprint:
            return Conflict("idempotency_conflict")
        if not conn.scalar(
            select(t.agent_draft.c.id).where(
                t.agent_draft.c.id == detail["draftId"],
                draft_visible(actor),
            )
        ):
            raise _missing()
        return Recorded(detail["value"])

    def handle(conn: Connection):
        pointer.lock_latest(conn)
        conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": 485901231})
        conn.execute(select(q.c.id).where(q.c.id == identifier).with_for_update())
        row = visible(conn)
        if hidden_questions(conn, actor.id, (identifier,)).get(identifier, True):
            return Conflict("evidence_unavailable")
        if row.state != "done" or row.kind != "draft" or not row.screen.startswith("registry:"):
            return Conflict("draft_unavailable")
        stage = row.screen.removeprefix("registry:")
        try:
            stored = StoredAnswer.model_validate(row.answer)
            if body.block >= len(stored.blocks):
                return Conflict("draft_unavailable")
            block = stored.blocks[body.block]
            if not isinstance(block, Draft) or block.reason is not None:
                return Conflict("draft_unavailable")
            if not block.text.strip() or find_secrets(block.text.encode("utf-8")):
                return Conflict("draft_unavailable")
            digest = hashlib.sha256(canonical_json(row.answer)).hexdigest()
        except (ValidationError, ValueError, TypeError, UnicodeError):
            return Conflict("draft_unavailable")
        projects = union(
            select(t.ask_question_project.c.project_id).where(
                t.ask_question_project.c.question_id == identifier
            ),
            select(t.ask_source.c.project_id).where(
                t.ask_source.c.question_id == identifier, t.ask_source.c.project_id.is_not(None)
            ),
        ).subquery()
        sources = tuple(
            conn.execute(
                select(
                    projects.c.project_id,
                    literal("ask").label("kind"),
                    literal(identifier).label("source_id"),
                    literal(digest).label("source_digest"),
                )
            )
        )
        created = create_in_transaction(
            conn,
            http,
            actor,
            stage,
            av.Changes(prompts={stage: block.text}),
            av.effective(conn, installed),
            sources,
        )
        if isinstance(created, Conflict):
            return created
        value = {"id": created, "revision": 1}
        conn.execute(
            insert(t.audit_log).values(
                actor_id=actor.id,
                action="ask_draft.command",
                detail={
                    "key": ctx.idempotency_key,
                    "fingerprint": fingerprint,
                    "questionId": identifier,
                    "draftId": created,
                    "sourceDigest": digest,
                    "value": value,
                },
            )
        )
        return Recorded(value)

    return run_command(ctx, "ask-draft", identifier, body, handle, replay=replay)
