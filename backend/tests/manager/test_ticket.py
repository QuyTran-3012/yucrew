import json

import pytest

from aegisflow.manager.ticket import Ticket, TicketFailure, parse_ticket

ACTIONS = (
    "retry_with_guidance",
    "stronger_model",
    "other_cli",
    "back_to_task",
    "split_tasks",
    "prepare_environment",
    "rerun_check",
    "ask_owner",
)
QUESTION = {
    "stuck": "blocked",
    "question": "Choose?",
    "options": [
        {"label": "A", "effect": "One", "changes_plan": False},
        {"label": "B", "effect": "Two", "changes_plan": True},
    ],
}


def payload(action="retry_with_guidance"):
    return {
        "cause": "failed",
        "evidence": [{"source": "S1", "line": None, "text": "failure"}],
        "action": action,
        "target_task": "TASK-1" if action == "back_to_task" else None,
        "guidance": None if action in ("prepare_environment", "rerun_check", "ask_owner") else "Fix it",
        "question": QUESTION if action == "ask_owner" else None,
    }


def parse(value):
    return parse_ticket(value, sources={"S1"}, tasks={"TASK-1"})


@pytest.mark.parametrize("action", ACTIONS)
def test_each_action(action):
    result = parse(json.dumps(payload(action)))
    assert isinstance(result, Ticket)
    assert result.action == action


@pytest.mark.parametrize(
    "changes",
    [
        {"action": "unknown"},
        {"target_task": "TASK-1"},
        {"action": "back_to_task"},
        {"guidance": None},
        {"question": QUESTION},
        {"action": "ask_owner", "guidance": None},
        {"target_task": "TASK-2"},
        {"evidence": [{"source": "S2", "line": None, "text": "x"}]},
        {"extra": 1},
        {"evidence": []},
        {"cause": ""},
        {"guidance": ""},
        {"evidence": [{"source": "S1", "line": True, "text": "x"}]},
        {
            "question": {**QUESTION, "options": QUESTION["options"][:1]},
            "action": "ask_owner",
            "guidance": None,
        },
    ],
)
def test_invalid_combinations(changes):
    value = payload() | changes
    result = parse(json.dumps(value))
    assert isinstance(result, TicketFailure) and result.code == "ticket_invalid"


@pytest.mark.parametrize(
    "text",
    [
        "{} {}",
        "prefix {}",
        "{} suffix",
        '{"cause":1,"cause":2}',
        '{"x":NaN}',
        "```json\n{}\n``` extra",
        "```\n{}\n```\n```\n{}\n```",
    ],
)
def test_strict_json(text):
    result = parse(text)
    assert isinstance(result, TicketFailure) and result.code == "ticket_invalid"


def test_fence():
    assert isinstance(parse("```json\n" + json.dumps(payload()) + "\n```"), Ticket)
    assert isinstance(parse("```\n" + json.dumps(payload()) + "\n```"), Ticket)


def test_empty_and_limits():
    for value, code in ((None, "no_answer"), ("  ", "ticket_empty"), ("x" * 1_000_000, "ticket_too_long")):
        result = parse(value)
        assert isinstance(result, TicketFailure) and result.code == code


@pytest.mark.parametrize(
    "changes",
    [
        {"cause": "x" * 601},
        {"guidance": "x" * 1501},
        {"evidence": [{"source": "S1", "line": 1, "text": "x" * 301}]},
        {"evidence": [{"source": "S1", "line": 1, "text": "x"}] * 6},
        {"action": "ask_owner", "question": {**QUESTION, "options": QUESTION["options"] * 2}},
        {
            "action": "ask_owner",
            "question": {
                **QUESTION,
                "options": [QUESTION["options"][0] | {"changes_plan": 1}, QUESTION["options"][1]],
            },
        },
    ],
)
def test_field_bounds_and_strict_types(changes):
    result = parse(json.dumps(payload() | changes))
    assert isinstance(result, TicketFailure) and result.code == "ticket_invalid"


def test_optional_guidance_for_owner_and_three_options():
    value = payload("ask_owner") | {
        "guidance": "Explain",
        "question": {**QUESTION, "options": QUESTION["options"] + [QUESTION["options"][0]]},
    }
    assert isinstance(parse(json.dumps(value)), Ticket)
