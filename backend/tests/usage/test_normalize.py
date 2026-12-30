import json
from pathlib import Path

import pytest

from aegisflow.usage.normalize import normalize
from aegisflow.usage.parser import parse_receipt


def sample(version, usage):
    event_type = "result" if version.startswith("claude") else "turn.completed"
    result = parse_receipt(version, {"type": event_type, "usage": usage}, call_id="call")
    assert result is not None
    return result


def test_claude_and_missing_counters():
    record = normalize(
        sample(
            "claude/2.1.319",
            {
                "input_tokens": 2,
                "cache_read_input_tokens": 100,
                "cache_creation_input_tokens": 10,
                "output_tokens": 4,
            },
        ),
        convention="cache_outside_input",
    )
    assert (record.input_total, record.tokens_total, record.cache_status) == (112, 116, "complete")
    missing = normalize(
        sample("claude/2.1.319", {"input_tokens": 2, "cache_read_input_tokens": 100, "output_tokens": 4}),
        convention="cache_outside_input",
    )
    assert missing.input_total is None and missing.tokens_total is None and missing.cache_status == "partial"


def test_codex_inside_input_and_missing():
    s = sample(
        "codex/0.167.0",
        {"input_tokens": 120, "cached_input_tokens": 80, "output_tokens": 10, "reasoning_output_tokens": 3},
    )
    record = normalize(s, convention="cache_inside_input")
    assert (
        record.input_total,
        record.input_uncached,
        record.tokens_total,
        record.reasoning_output,
        record.cache_status,
    ) == (120, 40, 130, 3, "partial")
    partial = normalize(
        sample("codex/0.167.0", {"input_tokens": 120, "output_tokens": 10}), convention="cache_inside_input"
    )
    assert partial.tokens_total == 130 and partial.cache_status == "missing"
    no_output = normalize(
        sample("codex/0.167.0", {"input_tokens": 120, "cached_input_tokens": 80}),
        convention="cache_inside_input",
    )
    assert no_output.tokens_total is None and no_output.cache_status == "partial"
    with pytest.raises(ValueError):
        normalize(
            sample("codex/0.167.0", {"input_tokens": 1, "cached_input_tokens": 2}),
            convention="cache_inside_input",
        )


def test_req071_corpus_totals():
    path = Path(__file__).parents[1] / "fixtures/req071/receipts.json"
    rows = json.loads(path.read_text())
    unique = {}
    for row in rows:
        input_total = row.get("input_total", row["input_uncached"] + row["cache_read"] + row["cache_write"])
        event = {
            "type": "turn.completed",
            "usage": {
                "input_tokens": input_total,
                "cached_input_tokens": row["cache_read"],
                "output_tokens": row["output_total"],
                "reasoning_output_tokens": row["reasoning_output"],
            },
        }
        parsed = parse_receipt("codex/0.167.0", event, call_id=row["provider_call_id"])
        assert parsed is not None
        record = normalize(parsed, convention="cache_inside_input")
        key = (row["provider"], row["source_namespace"], row["provider_call_id"])
        if key in unique:
            assert (unique[key].input_total, unique[key].cache_read, unique[key].output_total) == (
                record.input_total,
                record.cache_read,
                record.output_total,
            )
        unique[key] = record
    assert len(unique) == 47
    assert sum(r.input_total for r in unique.values()) == 366720
    assert sum(r.cache_read for r in unique.values()) == 162107
    assert sum(r.output_total for r in unique.values()) == 1942
    assert sum(r.tokens_total for r in unique.values()) == 368662
