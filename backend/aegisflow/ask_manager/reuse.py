"""Tìm câu cũ còn đủ điều kiện để kiểm lại dữ liệu."""

import json
from datetime import timedelta
from hashlib import sha256

from pydantic import ValidationError
from sqlalchemy import select

from aegisflow.ask_manager import catalogue, instructions, payload, provider, reading
from aegisflow.ask_manager.output import StoredAnswer
from aegisflow.db import tables as t
from aegisflow.usage.policy import day_of


def prompt_digest(scope):
    return sha256(
        json.dumps([instructions.TEXT, catalogue.described(scope)], sort_keys=True).encode()
    ).hexdigest()


def candidate(conn, question, chat, scope, defaults, budget, now):
    if question.kind not in ("chat", "explain") or question.position != 1 or question.reused_from:
        return None
    account = provider.pick(conn, "cheap", defaults, now)
    if isinstance(account, provider.Unavailable):
        return None
    model = account.model
    q, c = t.ask_question, t.ask_conversation
    rows = conn.execute(
        select(q)
        .join(c, q.c.conversation_id == c.c.id)
        .where(
            c.c.actor_id == chat.actor_id,
            c.c.project_id.is_not_distinct_from(chat.project_id),
            c.c.screen == chat.screen,
            c.c.expires_at > now,
            q.c.state == "done",
            q.c.position == 1,
            q.c.kind == question.kind,
            q.c.language == question.language,
            q.c.model == model,
            q.c.reused_from.is_(None),
            q.c.id != question.id,
            q.c.created_at > question.created_at - timedelta(hours=26),  # đủ cho ngày đổi giờ
        )
        .order_by(q.c.created_at.desc(), q.c.id.desc())
    )
    for row in rows:
        if day_of(budget, row.created_at) != day_of(budget, question.created_at):
            continue
        if " ".join(payload._mask(row.text).split()) != " ".join(payload._mask(question.text).split()):
            continue
        if reading.hidden_questions(conn, chat.actor_id, (row.id,)).get(row.id, True):
            continue
        try:
            answer = StoredAnswer.model_validate(row.answer)
        except (ValidationError, ValueError, TypeError):
            continue
        if not answer.calls or answer.prompt != prompt_digest(scope):
            continue
        return row, answer
    return None
