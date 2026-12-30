"""Hợp đồng và bộ đọc phiếu chẩn đoán."""

import json
import re
from collections.abc import Collection
from typing import Annotated, Literal, Self

from pydantic import Field, ValidationError, model_validator

from aegisflow.contracts.base import Contract, Flag, Id, TaskKey, Text

Action = Literal[
    "retry_with_guidance",
    "stronger_model",
    "other_cli",
    "back_to_task",
    "split_tasks",
    "prepare_environment",
    "rerun_check",
    "ask_owner",
]
ShortText = Annotated[str, Field(strict=True, min_length=1, max_length=300, pattern=r"\S")]


class Evidence(Contract):
    source: Id
    line: Annotated[int, Field(strict=True)] | None
    text: ShortText


class Option(Contract):
    label: Text
    effect: Text
    changes_plan: Flag


class Question(Contract):
    stuck: Text
    question: Text
    options: Annotated[tuple[Option, ...], Field(min_length=2, max_length=3)]


class Ticket(Contract):
    cause: Annotated[str, Field(strict=True, min_length=1, max_length=600, pattern=r"\S")]
    evidence: Annotated[tuple[Evidence, ...], Field(min_length=1, max_length=5)]
    action: Action
    target_task: TaskKey | None
    guidance: Annotated[str, Field(strict=True, min_length=1, max_length=1500, pattern=r"\S")] | None
    question: Question | None

    @model_validator(mode="after")
    def combinations(self) -> Self:
        if (self.action == "back_to_task") != (self.target_task is not None):
            raise ValueError("target_task")
        if (self.action == "ask_owner") != (self.question is not None):
            raise ValueError("question")
        if self.guidance is None and self.action not in {"prepare_environment", "rerun_check", "ask_owner"}:
            raise ValueError("guidance")
        return self


class TicketFailure(Contract):
    code: Literal["ticket_invalid", "ticket_empty", "ticket_too_long", "no_answer"]


def _pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _constant(value: str) -> None:
    raise ValueError("invalid constant")


def parse_ticket(
    answer: str | None, *, sources: Collection[str], tasks: Collection[str]
) -> Ticket | TicketFailure:
    if answer is None:
        return TicketFailure(code="no_answer")
    if len(answer) > 65536:
        return TicketFailure(code="ticket_too_long")
    try:
        if len(answer.encode("utf-8")) > 65536:
            return TicketFailure(code="ticket_too_long")
        text = answer.strip()
        if not text:
            return TicketFailure(code="ticket_empty")
        if text.startswith("```"):
            match = re.fullmatch(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n```", text, re.DOTALL)
            if match is None:
                return TicketFailure(code="ticket_invalid")
            text = match.group(1)
        value = json.loads(text, object_pairs_hook=_pairs, parse_constant=_constant)
        ticket = Ticket.model_validate(value)
        if any(piece.source not in sources for piece in ticket.evidence):
            return TicketFailure(code="ticket_invalid")
        if ticket.target_task is not None and ticket.target_task not in tasks:
            return TicketFailure(code="ticket_invalid")
        return ticket
    except (ValueError, TypeError, RecursionError, ValidationError):
        return TicketFailure(code="ticket_invalid")
