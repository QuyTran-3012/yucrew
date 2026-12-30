"""Các lệnh và trạng thái Ask Manager."""

import hashlib
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import Field
from sqlalchemy import func, select

from aegisflow.api.budget_policy import _context
from aegisflow.api.commands import Conflict, Recorded, run_command
from aegisflow.api.errors import ApiError
from aegisflow.api.paging import page
from aegisflow.api.security import require_actor, writer
from aegisflow.api.sessions import Actor
from aegisflow.ask_manager import history, ledger, provider
from aegisflow.ask_manager.ledger import Limits
from aegisflow.contracts.base import Contract, canonical_json
from aegisflow.db import tables as t
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.orchestration.selector import model_defaults, settings_model_defaults
from aegisflow.usage.policy import day_of

router = APIRouter()
Writer = Annotated[Actor, Depends(writer)]
Reader = Annotated[Actor, Depends(require_actor)]


class AskQuestion(Contract):
    text: str
    kind: Literal["chat", "explain", "draft"]
    language: Literal["en", "vi"]
    again: bool = False


class AskStart(AskQuestion):
    projectId: str | None
    screen: str


class Empty(Contract):
    pass


class AskTierState(Contract):
    ready: bool
    code: str | None
    returnsAt: datetime | None
    kind: Literal["subscription", "api_key"] | None = None
    account: str | None = None
    model: str | None = None


class AskFundState(Contract):
    held: int
    used: int
    limit: int | None


class AskState(Contract):
    cheap: AskTierState
    strong: AskTierState
    fund: AskFundState


class AskFindingView(Contract):
    kind: Literal["finding", "maybe"]
    text: str
    sources: tuple[int, ...]


class AskTableView(Contract):
    kind: Literal["table"]
    result: int
    title: str | None


class AskDraftView(Contract):
    kind: Literal["draft"]
    text: str
    reason: Literal["secret", "unstable"] | None


class AskOpenView(Contract):
    kind: Literal["open"]
    route: str | None


AskBlockView = Annotated[
    AskFindingView | AskTableView | AskDraftView | AskOpenView, Field(discriminator="kind")
]


class AskSourceView(Contract):
    kind: str
    title: str | None
    requestKey: str | None
    runNumber: int | None
    route: str | None


class AskResultView(Contract):
    name: str
    columns: tuple[str, ...]
    labels: tuple[str | None, ...]
    rows: tuple[tuple[str | int | float | bool | None, ...], ...]
    text: str | None
    more: bool
    asOf: datetime


class AskAnswerView(Contract):
    blocks: tuple[AskBlockView, ...]
    results: tuple[AskResultView, ...]
    noSource: bool
    asOf: datetime | None
    sources: tuple[AskSourceView, ...]


class AskQuestionView(Contract):
    id: str
    position: int
    kind: str
    language: str
    state: str
    reason: str | None
    createdAt: datetime
    endedAt: datetime | None
    model: str | None
    tokens: int | None
    reusedAt: datetime | None
    hidden: bool
    text: str | None
    answer: AskAnswerView | None


class AskConversationBase(Contract):
    id: str
    title: str | None
    projectId: str | None
    projectName: str | None
    screen: str
    createdAt: datetime
    updatedAt: datetime


class AskConversationItem(AskConversationBase):
    state: str | None


class AskConversationList(Contract):
    items: tuple[AskConversationItem, ...]
    nextCursor: str | None


class AskConversationView(AskConversationBase):
    questions: tuple[AskQuestionView, ...]


def _question(body: AskQuestion) -> history.NewQuestion:
    return history.NewQuestion(text=body.text, kind=body.kind, language=body.language, again=body.again)


def _id(actor: Actor, operation: str, key: str) -> str:
    return hashlib.sha256(canonical_json([actor.id, operation, key])).hexdigest()


def _record(asked: history.Asked) -> Recorded:
    return Recorded(
        {"conversationId": asked.conversation_id, "questionId": asked.question_id, "state": asked.state}
    )


@router.post("/api/v1/ask-manager/conversations")
def start(body: AskStart, http: Request, actor: Writer):
    ctx = _context(None, http, actor)
    identity = _id(actor, "ask-start", ctx.idempotency_key)

    def handle(conn):
        return _record(history.start(conn, actor.id, identity, body.projectId, body.screen, _question(body)))

    return run_command(ctx, "ask-start", identity, Empty(), handle, replay=handle)


@router.post("/api/v1/ask-manager/conversations/{identity}/questions")
def ask(identity: str, body: AskQuestion, http: Request, actor: Writer):
    ctx = _context(None, http, actor)
    question_id = _id(actor, "ask-question", ctx.idempotency_key)

    def handle(conn):
        return _record(history.ask(conn, actor.id, question_id, identity, _question(body)))

    return run_command(ctx, "ask-question", identity, Empty(), handle, replay=handle)


@router.post("/api/v1/ask-manager/questions/{identity}/cancel")
def cancel(identity: str, http: Request, actor: Writer):
    def handle(conn):
        state = history.stop(conn, actor.id, identity)
        if state is None:
            raise ApiError(404, "not_found", "Not found")
        return Recorded({"questionId": identity, "state": state})

    return run_command(_context(None, http, actor), "ask-cancel", identity, Empty(), handle, replay=handle)


@router.delete("/api/v1/ask-manager/conversations/{identity}")
def remove(identity: str, http: Request, actor: Writer):
    def handle(conn):
        if not history.remove(conn, actor.id, identity):
            raise ApiError(404, "not_found", "Not found")
        return Recorded({"conversationId": identity})

    return run_command(
        _context(None, http, actor), "ask-remove", identity, Empty(), handle, replay=lambda _: None
    )


@router.get("/api/v1/ask-manager/state", response_model=AskState)
def state(http: Request, actor: Reader) -> AskState:
    defaults = model_defaults(EnginePolicy(model_defaults=settings_model_defaults(http.app.state.settings)))
    with http.app.state.engine.connect() as conn:
        now = conn.scalar(select(func.clock_timestamp()))
        assert now is not None

        facts = provider.load_facts(conn, now)
        waiting = provider.waiting_accounts(conn)

        def tier(name: Literal["cheap", "strong"]) -> AskTierState:
            result = provider.pick(conn, name, defaults, now, facts=facts, waiting=waiting)
            if isinstance(result, provider.Unavailable):
                return AskTierState(ready=False, code=result.code, returnsAt=result.returns_at)
            label = conn.scalar(select(t.runtime_account.c.label).where(t.runtime_account.c.id == result.id))
            return AskTierState(
                ready=True,
                code=None,
                returnsAt=None,
                kind="api_key" if result.kind == "api_key" else "subscription",
                account=label if actor.kind == "owner" else None,
                model=result.model if actor.kind == "owner" else None,
            )

        day = day_of(http.app.state.budget_policy, now)
        fund = conn.execute(
            select(t.budget_fund).where(t.budget_fund.c.scope == "ask_day", t.budget_fund.c.period == day)
        ).first()
        return AskState(
            cheap=tier("cheap"),
            strong=tier("strong"),
            fund=AskFundState(
                held=fund.held_tokens if fund else 0,
                used=fund.spent_tokens if fund else 0,
                limit=fund.limit_tokens if fund else Limits().day_tokens,
            ),
        )


@router.get("/api/v1/ask-manager/conversations", response_model=AskConversationList)
def list_conversations(http: Request, actor: Reader, projectId: str | None = None, cursor: str | None = None):
    from aegisflow.ask_manager import reading

    with http.app.state.engine.connect() as conn:
        return reading.conversations(conn, actor.id, projectId, cursor)


@router.get("/api/v1/ask-manager/conversations/{identity}", response_model=AskConversationView)
def read_conversation(identity: str, http: Request, actor: Reader):
    from aegisflow.ask_manager import reading

    with http.app.state.engine.connect() as conn:
        return reading.conversation(conn, actor.id, identity)


class AskResolveBody(Contract):
    actualTokens: Annotated[int, Field(strict=True, ge=0, le=2**53 - 1)] | None


class AskCallView(Contract):
    id: str
    projectIds: tuple[str, ...]
    model: str
    kind: str | None
    reserved: int
    spent: int
    held: int
    pendingSince: datetime | None
    sentAt: datetime | None
    createdAt: datetime


class AskCallPage(Contract):
    items: tuple[AskCallView, ...]
    nextCursor: str | None


def _owner(actor: Actor) -> None:
    if actor.kind != "owner":
        raise ApiError(403, "owner_required", "Only the owner can do this")


@router.get("/api/v1/ask-manager/calls", response_model=AskCallPage)
def calls(
    http: Request,
    actor: Reader,
    status: Literal["pending", "held", "settled"] | None = None,
    cursor: str | None = None,
    limit: int = 50,
) -> AskCallPage:
    _owner(actor)
    c, q, p = t.ask_call, t.ask_question, t.ask_call_project
    query = select(c, q.c.kind).outerjoin(q, q.c.id == c.c.question_id)
    if status is not None:
        query = query.where(c.c.status == status)
    with http.app.state.engine.connect() as conn:
        rows, next_cursor = page(
            conn, query, c.c.created_at, c.c.id, cursor=cursor, limit=limit, descending=True
        )
        ids = [row.id for row in rows]
        links = conn.execute(
            select(p.c.call_id, p.c.project_id).where(p.c.call_id.in_(ids)).order_by(p.c.project_id)
        ).all()
        projects: dict[str, list[str]] = {identity: [] for identity in ids}
        for link in links:
            projects[link.call_id].append(link.project_id)
        return AskCallPage(
            items=tuple(
                AskCallView(
                    id=row.id,
                    projectIds=tuple(projects[row.id]),
                    model=row.model,
                    kind=row.kind,
                    reserved=row.reserved_tokens,
                    spent=row.spent_tokens,
                    held=max(row.reserved_tokens - row.spent_tokens, 0) if row.status != "settled" else 0,
                    pendingSince=row.pending_since,
                    sentAt=row.sent_at,
                    createdAt=row.created_at,
                )
                for row in rows
            ),
            nextCursor=next_cursor,
        )


@router.post("/api/v1/ask-manager/calls/{identity}/resolve")
def resolve_call(identity: str, body: AskResolveBody, http: Request, actor: Writer):
    _owner(actor)
    ctx = _context(None, http, actor)
    key = _id(actor, "ask-resolve", ctx.idempotency_key)
    fingerprint = hashlib.sha256(canonical_json([identity, body.model_dump(mode="json")])).hexdigest()

    def replay(conn):
        row = conn.execute(
            select(t.audit_log.c.detail).where(
                t.audit_log.c.actor_id == actor.id,
                t.audit_log.c.action == "ask.budget_resolved",
                t.audit_log.c.detail["commandKey"].as_string() == key,
            )
        ).first()
        if row is None:
            return None
        if row.detail["fingerprint"] != fingerprint:
            return Conflict("idempotency_conflict")
        values = {name: row.detail[name] for name in ("spent", "released", "over")}
        return Recorded({"status": "settled"} | values)

    def handle(conn):
        if "\x00" in identity:
            raise ApiError(404, "not_found", "Not found")
        try:
            result = ledger.resolve(
                conn,
                identity,
                body.actualTokens,
                actor_id=actor.id,
                command={"commandKey": key, "fingerprint": fingerprint},
            )
        except LookupError:
            raise ApiError(404, "not_found", "Not found") from None
        except ValueError:
            return Conflict("call_not_pending")
        return Recorded(result.model_dump(mode="json"))

    return run_command(ctx, "ask-resolve", identity, body, handle, replay=replay)
