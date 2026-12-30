"""Vòng đời lưu trữ hội thoại Ask Manager."""

import hashlib
import re
from datetime import datetime, timedelta
from typing import Literal

from sqlalchemy import Connection, Engine, delete, func, insert, select, update

from aegisflow.api.errors import ApiError
from aegisflow.ask_manager import access, jobs
from aegisflow.context.projection import mask_secrets
from aegisflow.contracts.base import Contract, canonical_json
from aegisflow.db import tables as t
from aegisflow.db.engine import bound_locks


class NewQuestion(Contract):
    text: str
    kind: Literal["chat", "explain", "draft", "report"]
    language: Literal["en", "vi"]
    again: bool = False


class Asked(Contract):
    conversation_id: str
    question_id: str
    state: str
    created: bool


def _error(status: int, code: str) -> ApiError:
    return ApiError(status, code, code.replace("_", " ").capitalize())


def _lock(conn: Connection, actor_id: str) -> None:
    digest = hashlib.sha256(canonical_json(["ask", actor_id])).digest()
    conn.execute(select(func.pg_advisory_xact_lock(int.from_bytes(digest[:8], "big", signed=True))))


def _validate(question: NewQuestion, screen: str) -> str:
    text = question.text.strip()
    if (
        not 1 <= len(text) <= 4000
        or "\x00" in text
        or any(0xD800 <= ord(char) <= 0xDFFF for char in text)
        or not re.fullmatch(r"(ask|manager|fleet|registry|cost|requests|run)(:[A-Za-z0-9_-]{1,60})?", screen)
    ):
        raise _error(422, "invalid_question")
    return mask_secrets(text.encode()).decode()


def _save(
    conn: Connection,
    actor_id: str,
    key_digest: str,
    conversation_id: str,
    project_id: str | None,
    screen: str,
    question: NewQuestion,
    text: str,
    now: datetime,
    *,
    starting: bool,
    report: dict | None = None,
) -> Asked:
    scope = access.resolve(conn, actor_id, project_id)
    if question.kind == "draft" and (not screen.startswith("registry:") or not scope.is_owner):
        raise _error(403, "forbidden")
    identity = [text, question.kind, question.language, screen, project_id, conversation_id, question.again]
    if report is not None:
        identity.append({k: report[k] for k in ("kind", "project_id", "request_id")})
    digest = hashlib.sha256(canonical_json(identity)).hexdigest()
    existing = conn.execute(select(t.ask_question).where(t.ask_question.c.id == key_digest)).first()
    if existing is not None:
        if existing.input_digest != digest:
            raise _error(409, "idempotency_conflict")
        return Asked(
            conversation_id=conversation_id, question_id=key_digest, state=existing.state, created=False
        )
    open_states = ("queued", "running")
    if conn.scalar(
        select(func.count())
        .select_from(t.ask_question)
        .where(t.ask_question.c.conversation_id == conversation_id, t.ask_question.c.state.in_(open_states))
    ):
        raise _error(409, "question_open")
    count = conn.scalar(
        select(func.count())
        .select_from(t.ask_question.join(t.ask_conversation))
        .where(t.ask_conversation.c.actor_id == actor_id, t.ask_question.c.state.in_(open_states))
    )
    if count is not None and count >= 5:
        raise _error(409, "too_many_open")
    if starting:
        conn.execute(
            insert(t.ask_conversation).values(
                id=conversation_id,
                actor_id=actor_id,
                project_id=project_id,
                screen=screen,
                title=" ".join(text.splitlines())[:80],
                created_at=now,
                updated_at=now,
                expires_at=now + timedelta(days=30),
            )
        )
    else:
        conn.execute(
            update(t.ask_conversation)
            .where(t.ask_conversation.c.id == conversation_id)
            .values(updated_at=now)
        )
    position = conn.scalar(
        select(func.coalesce(func.max(t.ask_question.c.position), 0)).where(
            t.ask_question.c.conversation_id == conversation_id
        )
    )
    assert position is not None
    conn.execute(
        insert(t.ask_question).values(
            id=key_digest,
            conversation_id=conversation_id,
            position=position + 1,
            kind=question.kind,
            language=question.language,
            text=text,
            state="queued",
            input_digest=digest,
            reused_from=key_digest if question.again else None,
            created_at=now,
        )
    )
    if report is not None:
        conn.execute(insert(t.ask_report).values(id=key_digest, question_id=key_digest, **report))
    if project_id is not None:
        conn.execute(insert(t.ask_question_project).values(question_id=key_digest, project_id=project_id))
    return Asked(conversation_id=conversation_id, question_id=key_digest, state="queued", created=True)


def start(
    conn: Connection,
    actor_id: str,
    key_digest: str,
    project_id: str | None,
    screen: str,
    question: NewQuestion,
    now: datetime | None = None,
    *,
    report: dict | None = None,
) -> Asked:
    _lock(conn, actor_id)
    text = _validate(question, screen)
    now = now or conn.scalar(select(func.clock_timestamp()))
    assert now is not None
    conversation_id = hashlib.sha256(key_digest.encode()).hexdigest()
    existing = conn.execute(
        select(t.ask_conversation.c.actor_id, t.ask_conversation.c.expires_at).where(
            t.ask_conversation.c.id == conversation_id
        )
    ).first()
    if existing is not None and (existing.actor_id != actor_id or existing.expires_at <= now):
        raise _error(404, "not_found")
    return _save(
        conn,
        actor_id,
        key_digest,
        conversation_id,
        project_id,
        screen,
        question,
        text,
        now,
        starting=True,
        report=report,
    )


def ask(
    conn: Connection,
    actor_id: str,
    key_digest: str,
    conversation_id: str,
    question: NewQuestion,
    now: datetime | None = None,
) -> Asked:
    _lock(conn, actor_id)
    _validate(question, "ask")
    if "\x00" in conversation_id:
        raise _error(404, "not_found")
    now = now or conn.scalar(select(func.clock_timestamp()))
    assert now is not None
    row = conn.execute(
        select(t.ask_conversation).where(
            t.ask_conversation.c.id == conversation_id,
            t.ask_conversation.c.actor_id == actor_id,
            t.ask_conversation.c.expires_at > now,
        )
    ).first()
    if row is None:
        raise _error(404, "not_found")
    text = _validate(question, row.screen)
    return _save(
        conn,
        actor_id,
        key_digest,
        conversation_id,
        row.project_id,
        row.screen,
        question,
        text,
        now,
        starting=False,
    )


def delete_conversation(conn, conversation_id: str, now: datetime | None = None) -> None:
    questions = conn.scalars(
        select(t.ask_question.c.id)
        .where(t.ask_question.c.conversation_id == conversation_id)
        .order_by(t.ask_question.c.id)
    ).all()
    for question_id in questions:
        jobs.cancel(conn, question_id, now=now)
    conn.execute(delete(t.ask_conversation).where(t.ask_conversation.c.id == conversation_id))


def remove(conn: Connection, actor_id: str, conversation_id: str, now: datetime | None = None) -> bool:
    """Xóa cuộc của chính mình; khóa chung với `ask` để không có câu mới chen vào giữa."""
    _lock(conn, actor_id)
    if "\x00" in conversation_id or not conn.scalar(
        select(t.ask_conversation.c.id)
        .where(t.ask_conversation.c.id == conversation_id, t.ask_conversation.c.actor_id == actor_id)
        .with_for_update()
    ):
        return False
    delete_conversation(conn, conversation_id, now)
    return True


def stop(conn: Connection, actor_id: str, question_id: str, now: datetime | None = None) -> str | None:
    """Dừng câu của chính mình, trả trạng thái sau đó; None khi không có hoặc của người khác."""
    query = (
        select(t.ask_question.c.state)
        .select_from(t.ask_question.join(t.ask_conversation))
        .where(t.ask_question.c.id == question_id, t.ask_conversation.c.actor_id == actor_id)
    )
    if "\x00" in question_id or conn.scalar(query) is None:
        return None
    jobs.cancel(conn, question_id, now=now)
    return conn.scalar(query)


def prune(engine: Engine, now: datetime, limit: int = 50) -> int:
    count = 0
    for _ in range(limit):
        with engine.begin() as conn:
            bound_locks(conn)
            conversation_id = conn.scalar(
                select(t.ask_conversation.c.id)
                .where(t.ask_conversation.c.expires_at <= now)
                .order_by(t.ask_conversation.c.expires_at, t.ask_conversation.c.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if conversation_id is None:
                break
            delete_conversation(conn, conversation_id, now)
            count += 1
    return count
