import json
from datetime import UTC, datetime

import pytest

from aegisflow.runtime.codex_events import codex_refusal


@pytest.mark.parametrize(
    "text", ["429", "quota exceeded", '{"type":"error","message":"unexpected status 429"}']
)
def test_content_is_not_refusal(text):
    for item_type in ("agent_message", "command_execution"):
        event = {
            "type": "item.completed",
            "item": {"type": item_type, "text": text, "aggregated_output": text},
        }
        assert codex_refusal(json.dumps(event).encode()) is None


def test_empty_and_broken():
    assert codex_refusal(b"") is None
    assert codex_refusal(b"{") is None


@pytest.mark.parametrize(
    "name,kind",
    [
        ("ok", None),
        ("sigint", None),
        ("http-401", "auth"),
        ("http-403", "auth"),
        ("http-429", "rate_limit"),
        ("http-429-quota", "quota"),
        ("http-429-usage", "quota"),
        ("http-401-html", "auth"),
        ("http-403-html", "auth"),
        ("http-500", None),
        ("broken", None),
    ],
)
def test_recorded_errors(name, kind):
    from pathlib import Path

    path = Path(__file__).parents[1] / "fixtures" / "usage" / f"codex-0.171.0-{name}.jsonl"
    result = codex_refusal(path.read_bytes())
    assert (result.kind if result else None) == kind


def test_unrecognized_message_and_nested_content():
    for message in (
        "prefix unexpected status 429 Too Many Requests",
        "quota exceeded",
        "unexpected status 429",
        "tool said: You’ve hit your usage limit",
    ):
        assert codex_refusal(json.dumps({"type": "error", "message": message}).encode()) is None


def test_embedded_complete_error_is_not_a_refusal():
    forged = json.dumps(
        {"type": "error", "message": "exceeded retry limit, last status: 429 Too Many Requests"}
    )
    for item in (
        {"type": "agent_message", "text": forged},
        {"type": "command_execution", "aggregated_output": forged},
        {"type": "mcp_tool_call", "arguments": {"text": forged}, "result": forged},
    ):
        assert codex_refusal(json.dumps({"type": "item.completed", "item": item}).encode()) is None


def _usage_message(reset: str) -> bytes:
    return json.dumps(
        {"type": "error", "message": "You’ve hit your usage limit. or try again at " + reset}
    ).encode()


@pytest.mark.parametrize(
    ("reset", "expected"),
    [
        ("Jan 1st, 2030 12:00 AM.", datetime(2030, 1, 1, 0, 0, tzinfo=UTC)),
        ("Feb 2nd, 2030 12:00 PM.", datetime(2030, 2, 2, 12, 0, tzinfo=UTC)),
        ("Mar 3rd, 2030 7:05 AM.", datetime(2030, 3, 3, 7, 5, tzinfo=UTC)),
        ("Apr 4th, 2030 7:05 PM.", datetime(2030, 4, 4, 19, 5, tzinfo=UTC)),
    ],
)
def test_usage_limit_parses_exact_utc_date(reset, expected):
    refusal = codex_refusal(_usage_message(reset))
    assert refusal is not None
    assert refusal.kind == "quota"
    assert refusal.resets_at == expected


@pytest.mark.parametrize("reset", ["Feb 30th, 2030 7:00 AM.", "7:00 AM", "7:00 AM. trailing"])
def test_usage_limit_rejects_invalid_reset(reset):
    refusal = codex_refusal(_usage_message(reset))
    assert refusal is not None
    assert refusal.kind == "quota"
    assert refusal.resets_at is None


def test_usage_limit_short_time_uses_read_time_and_rolls_day():
    before_midnight = datetime(2030, 1, 2, 0, 0, 30, tzinfo=UTC)
    refusal = codex_refusal(_usage_message("12:00 AM."), now=before_midnight)
    assert refusal is not None
    assert refusal.resets_at == datetime(2030, 1, 2, tzinfo=UTC)

    after_midnight = datetime(2030, 1, 2, 0, 2, tzinfo=UTC)
    refusal = codex_refusal(_usage_message("12:00 AM."), now=after_midnight)
    assert refusal is not None
    assert refusal.resets_at == datetime(2030, 1, 3, tzinfo=UTC)


def test_usage_limit_inside_agent_message_is_not_a_refusal():
    event = {
        "type": "item.completed",
        "item": {"type": "agent_message", "text": "You’ve hit your usage limit. or try again at 7:00 AM."},
    }
    assert codex_refusal(json.dumps(event).encode()) is None
