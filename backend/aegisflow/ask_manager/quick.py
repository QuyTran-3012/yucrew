"""Các câu hỏi cố định không gọi model."""

import hashlib
from datetime import timedelta
from typing import Literal

from sqlalchemy import func, insert, select, update

from aegisflow.api.errors import ApiError
from aegisflow.ask_manager import access, catalogue, history, output, payload
from aegisflow.contracts.base import Contract, canonical_json
from aegisflow.db import tables as t


class AskQuick(Contract):
    name: Literal["cost_week", "running", "waiting", "today"]
    projectId: str | None
    conversationId: str | None
    language: Literal["en", "vi"]


TABLE = {
    "cost_week": ("cost_summary", {"days": 7, "by": "day"}, "Cost this week", "Chi phí tuần này"),
    "running": ("list_requests", {"status": "running"}, "Running requests", "Request đang chạy"),
    "waiting": ("list_requests", {"waiting_for_owner": True}, "Waiting for owner", "Đang chờ chủ dự án"),
    "today": ("list_decisions", {"days": 1}, "Decisions today", "Quyết định hôm nay"),
}


def prepare(engine, state, actor_id, identity, body):
    with engine.connect() as conn:
        existing = conn.execute(select(t.ask_question).where(t.ask_question.c.id == identity)).first()
        if existing is not None:
            return None, None
        project = body.projectId
        if body.conversationId is not None:
            if "\x00" in body.conversationId:
                raise ApiError(404, "not_found", "Not found")
            row = conn.execute(
                select(t.ask_conversation).where(
                    t.ask_conversation.c.id == body.conversationId,
                    t.ask_conversation.c.actor_id == actor_id,
                    t.ask_conversation.c.expires_at > func.clock_timestamp(),
                )
            ).first()
            if row is None:
                raise ApiError(404, "not_found", "Not found")
            project = row.project_id
        scope = access.resolve(conn, actor_id, project)
    context = catalogue.Context(
        scope,
        state.registry,
        state,
        state.budget_policy.timezone,
        state.settings.data_dir,
        state.agent_bundle,
    )
    name, args, _, _ = TABLE[body.name]
    result = catalogue.run(engine, context, name, args)
    if result.refused or result.result is None:
        code = result.refused or "unavailable"
        raise ApiError(
            404 if code == "not_found" else 409, code, "Not found" if code == "not_found" else "Unavailable"
        )
    return scope, result.result


def save(conn, actor_id, identity, body, scope, result):
    history._lock(conn, actor_id)
    digest = hashlib.sha256(canonical_json(body.model_dump(mode="json"))).hexdigest()
    existing = conn.execute(select(t.ask_question).where(t.ask_question.c.id == identity)).first()
    if existing is not None:
        if existing.input_digest != digest:
            raise ApiError(409, "idempotency_conflict", "Idempotency conflict")
        chat = conn.execute(
            select(t.ask_conversation).where(
                t.ask_conversation.c.id == existing.conversation_id,
                t.ask_conversation.c.actor_id == actor_id,
                t.ask_conversation.c.expires_at > func.clock_timestamp(),
            )
        ).first()
        if chat is None:
            raise ApiError(404, "not_found", "Not found")
        access.resolve(conn, actor_id, chat.project_id)
        return history.Asked(
            conversation_id=chat.id, question_id=identity, state=existing.state, created=False
        )
    if scope is None or result is None:
        raise ApiError(409, "unavailable", "Unavailable")
    now = conn.scalar(select(func.clock_timestamp()))
    assert now is not None
    chat_id = body.conversationId or hashlib.sha256(identity.encode()).hexdigest()
    if body.conversationId is not None:
        chat = conn.execute(
            select(t.ask_conversation).where(
                t.ask_conversation.c.id == chat_id,
                t.ask_conversation.c.actor_id == actor_id,
                t.ask_conversation.c.expires_at > now,
            )
        ).first()
        if chat is None or chat.project_id != scope.project_id:
            raise ApiError(404, "not_found", "Not found")
    projects = tuple(
        sorted(set(scope.project_ids) | {s.project_id for s in result.sources if s.project_id is not None})
    )
    if not payload.recheck(conn, actor_id, projects, result.sources):
        raise ApiError(404, "not_found", "Not found")
    label = TABLE[body.name][2 if body.language == "en" else 3]
    if body.conversationId is None:
        conn.execute(
            insert(t.ask_conversation).values(
                id=chat_id,
                actor_id=actor_id,
                project_id=scope.project_id,
                screen="manager",
                title=label,
                created_at=now,
                updated_at=now,
                expires_at=now + timedelta(days=30),
            )
        )
    else:
        conn.execute(
            update(t.ask_conversation).where(t.ask_conversation.c.id == chat_id).values(updated_at=now)
        )
    position = conn.scalar(
        select(func.coalesce(func.max(t.ask_question.c.position), 0)).where(
            t.ask_question.c.conversation_id == chat_id
        )
    )
    assert position is not None
    answer = output.clean(
        output.RawAnswer(blocks=(output.Table(kind="table", result=0, title=label),)),
        {},
        (result,),
        allow_draft=False,
    )
    stored = output.stored(answer, (result,), (), {})
    conn.execute(
        insert(t.ask_question).values(
            id=identity,
            conversation_id=chat_id,
            position=position + 1,
            kind="quick",
            language=body.language,
            text=label,
            state="done",
            input_digest=digest,
            answer=stored.model_dump(mode="json"),
            created_at=now,
            ended_at=now,
            as_of=result.as_of,
        )
    )
    if projects:
        conn.execute(
            insert(t.ask_question_project), [dict(question_id=identity, project_id=p) for p in projects]
        )
    if result.sources:
        conn.execute(
            insert(t.ask_source), [dict(question_id=identity, **s.model_dump()) for s in result.sources]
        )
    return history.Asked(conversation_id=chat_id, question_id=identity, state="done", created=True)
