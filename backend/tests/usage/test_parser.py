import hashlib
import json
from pathlib import Path

import pytest

from aegisflow.contracts.base import canonical_json
from aegisflow.usage.parser import UnsupportedVersion, parse_lines, parse_receipt, supports

CLAUDE = "claude/2.1.319"
CODEX = "codex/0.167.0"
FIXTURES = Path(__file__).parents[1] / "fixtures" / "usage"


def test_versions_and_identity():
    assert supports(CLAUDE) and supports("claude/2.1.332")
    assert supports(CODEX) and supports("codex/0.171.0")
    assert not supports("claude/99.0.0") and not supports("codex/99.0.0")
    event = {
        "type": "result",
        "session_id": "s",
        "uuid": "u",
        "usage": {"input_tokens": 2},
        "total_cost_usd": 0.25,
    }
    sample = parse_receipt(CLAUDE, event, call_id="fallback")
    assert sample is not None
    assert (sample.provider, sample.mode, sample.call_key, str(sample.reported_cost)) == (
        "claude",
        "final",
        "s/u",
        "0.25",
    )
    assert sample.raw_digest == hashlib.sha256(canonical_json(event)).hexdigest()
    assert parse_receipt(CLAUDE, {"type": "other"}) is None
    assert parse_receipt(CLAUDE, {"type": "result"}) is None
    codex = parse_receipt(
        CODEX, {"type": "turn.completed", "thread_id": "t", "turn_id": "v", "usage": {"input_tokens": 1}}
    )
    assert codex is not None and (codex.provider, codex.mode, codex.call_key) == ("openai", "delta", "t/v")
    fallback = parse_receipt(
        CODEX, {"type": "turn.completed", "usage": {"output_tokens": 1}}, call_id="fallback"
    )
    assert fallback is not None and fallback.call_key == "fallback"
    with pytest.raises(UnsupportedVersion, match="cli_version_unknown"):
        parse_receipt("unknown", {})


def test_parser_version_added_to_registry_works_without_parser_changes(monkeypatch, tmp_path):
    from aegisflow.usage import parser
    from aegisflow.usage.cli_versions import load_versions

    path = tmp_path / "versions.json"
    path.write_text(
        json.dumps(
            [
                {
                    "cli": "claude",
                    "version": "99.1.2",
                    "format": "claude-result-v1",
                    "date": "2026-12-31",
                    "note": "fake conformance version",
                }
            ]
        )
    )
    monkeypatch.setattr(parser, "_VERSIONS", load_versions(path))
    sample = parse_receipt("claude/99.1.2", {"type": "result", "usage": {"input_tokens": 5}})
    assert sample is not None and sample.counters.input_tokens == 5


@pytest.mark.parametrize(
    "document",
    [
        [{"cli": "claude", "version": "9", "format": "missing", "date": "2026-12-31", "note": "x"}],
        [
            {
                "cli": "claude",
                "version": "9",
                "format": "claude-result-v1",
                "date": "2026-12-31",
                "note": "x",
            },
            {
                "cli": "claude",
                "version": "9",
                "format": "claude-result-v1",
                "date": "2026-12-31",
                "note": "y",
            },
        ],
        [
            {
                "cli": "claude",
                "version": "9",
                "format": "claude-result-v1",
                "date": "2026-12-31",
                "note": "x",
                "surprise": True,
            }
        ],
    ],
)
def test_cli_version_registry_rejects_broken_entries(tmp_path, document):
    from aegisflow.usage.cli_versions import load_versions

    path = tmp_path / "versions.json"
    path.write_text(json.dumps(document))
    with pytest.raises(ValueError):
        load_versions(path)


@pytest.mark.parametrize("bad", [-1, 1.5, True, "private-value"])
def test_invalid_counter_is_redacted(bad):
    with pytest.raises(ValueError, match="invalid_counter") as error:
        parse_receipt(CLAUDE, {"type": "result", "usage": {"input_tokens": bad}})
    assert "private-value" not in str(error.value)


def test_lines_and_filtered_fixture():
    samples, skipped = parse_lines(CLAUDE, (FIXTURES / "claude.jsonl").read_text(), call_id="call")
    assert len(samples) == 1 and skipped == 3
    assert samples[0].counters.input_tokens == 2
    assert samples[0].counters.cache_read is None
    assert samples[0].counters.output_tokens == 4
    assert (
        parse_lines(CODEX, json.dumps({"type": "turn.completed", "usage": {"input_tokens": 7}}), call_id="c")[
            0
        ][0].counters.input_tokens
        == 7
    )


def test_codex_filtered_fixture():
    samples, skipped = parse_lines(CODEX, (FIXTURES / "codex.jsonl").read_text())
    assert skipped == 0 and len(samples) == 1
    assert samples[0].call_key == "thread/turn"
    assert samples[0].counters.input_tokens == 120
    assert samples[0].counters.cache_read == 80
    assert samples[0].counters.reasoning_output == 3


def test_turns_without_ids_get_separate_keys():
    turn = json.dumps({"type": "turn.completed", "usage": {"input_tokens": 7, "output_tokens": 1}})
    samples, skipped = parse_lines(CODEX, f"{turn}\n\n{turn}\n", call_id="attempt")
    assert [s.call_key for s in samples] == ["attempt/1", "attempt/2"] and skipped == 0


def test_unicode_line_separator_inside_a_string():
    event = {"type": "result", "result": "a\u2028b", "usage": {"input_tokens": 2, "output_tokens": 4}}
    samples, skipped = parse_lines(CLAUDE, json.dumps(event, ensure_ascii=False), call_id="attempt")
    assert len(samples) == 1 and skipped == 0


NEW_CLAUDE = "claude/2.1.332"
REAL_FIXTURES = FIXTURES / "claude-2.1.332"


def _fixture(name, kind):
    return (REAL_FIXTURES / f"{name}.{kind}.jsonl").read_text()


def _total(samples):
    from aegisflow.usage.normalize import normalize

    records = [normalize(sample, convention="cache_outside_input") for sample in samples]
    return sum((record.input_total or 0) + (record.output_total or 0) for record in records)


def test_claude_332_receipt_and_lines():
    event = {"type": "result", "usage": {"input_tokens": 1, "cache_read_input_tokens": 2}}
    sample = parse_receipt(NEW_CLAUDE, event)
    assert sample is not None and sample.counters.cache_read == 2
    assert parse_lines(NEW_CLAUDE, json.dumps(event))[0][0].counters.input_tokens == 1


@pytest.mark.parametrize(
    "name,expected,complete",
    [
        ("ok", (312, 54, 66, 84), True),
        ("sigint", (101, 17, 23, 31), False),
        ("sigkill", (101, 17, 23, 31), False),
    ],
)
def test_claude_fixture_usage(name, expected, complete):
    from aegisflow.usage.parser import claude_usage

    run = claude_usage(NEW_CLAUDE, _fixture(name, "stdout"), _fixture(name, "session").splitlines())
    assert run.complete is complete and len(run.samples) == 1
    c = run.samples[0].counters
    assert (c.input_tokens, c.output_tokens, c.cache_read, c.cache_write) == expected
    assert _total(run.samples) == (516 if complete else 172)
    if not complete:
        assert run.samples[0].reported_cost is None


def test_session_duplicates_resume_and_bad_lines():
    from aegisflow.usage.parser import parse_session

    lines = _fixture("ok", "session").splitlines()
    assistants = [json.loads(line) for line in lines if json.loads(line).get("type") == "assistant"]
    first, second = assistants
    low = json.loads(json.dumps(first))
    low["message"]["usage"]["output_tokens"] = 1
    zero = json.loads(json.dumps(first))
    zero["message"]["id"] = "resumed"
    zero["message"]["usage"] = dict.fromkeys(
        ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"), 0
    )
    error = json.loads(json.dumps(second))
    error["isApiErrorMessage"] = True
    error["message"]["id"] = "error"
    sample_lines = [json.dumps(x) for x in (low, first, low, zero, error, second)]
    sample_lines += ['{"type":', "[]", "x" * (8 * 1024 * 1024 + 1)]
    samples = parse_session(NEW_CLAUDE, sample_lines)
    assert len(samples) == 2 and _total(samples) == 516
    assert samples[0].counters.output_tokens == 17
    assert samples[0].mode == "delta"
    assert samples[0].call_key == f"{first['sessionId']}/{first['message']['id']}"
    assert samples[0].source_event_id == first["message"]["id"]


@pytest.mark.parametrize("bad", [-1, "7"])
def test_malformed_counters_fall_back_without_raising(bad):
    from aegisflow.usage.parser import claude_usage

    result = json.loads(_fixture("ok", "stdout").splitlines()[-1])
    result["usage"]["output_tokens"] = bad
    session = _fixture("sigkill", "session").splitlines()
    run = claude_usage(NEW_CLAUDE, json.dumps(result), session)
    assert not run.complete and _total(run.samples) == 172
    assistant = next(json.loads(line) for line in session if json.loads(line).get("type") == "assistant")
    assistant["message"]["usage"]["input_tokens"] = bad
    run = claude_usage(NEW_CLAUDE, _fixture("ok", "stdout"), session + [json.dumps(assistant)])
    assert not run.complete and _total(run.samples) == 172


def test_error_and_duplicate_results_are_incomplete():
    from aegisflow.usage.parser import claude_usage

    result = json.loads(_fixture("ok", "stdout").splitlines()[-1])
    session = _fixture("sigkill", "session").splitlines()
    result["is_error"] = True
    assert not claude_usage(NEW_CLAUDE, json.dumps(result), session).complete
    result["is_error"] = False
    run = claude_usage(NEW_CLAUDE, (json.dumps(result) + "\n") * 2, session)
    assert not run.complete and _total(run.samples) == 172


def test_session_bad_unicode_line_does_not_raise():
    from aegisflow.usage.parser import claude_usage

    run = claude_usage(NEW_CLAUDE, "", ["\ud800"])
    assert not run.complete and run.samples == ()


def test_invalid_counter_without_message_id_marks_incomplete():
    from aegisflow.usage.parser import claude_usage

    bad = {"type": "assistant", "message": {"usage": {"output_tokens": -1}}}
    run = claude_usage(NEW_CLAUDE, _fixture("ok", "stdout"), [json.dumps(bad)])
    assert not run.complete


def test_codex_run_usage_final_and_invalid():
    from aegisflow.usage.normalize import normalize
    from aegisflow.usage.parser import codex_usage

    event = {
        "type": "turn.completed",
        "usage": {
            "input_tokens": 312,
            "cached_input_tokens": 66,
            "output_tokens": 84,
            "reasoning_output_tokens": 24,
        },
    }
    run = codex_usage("codex/0.171.0", json.dumps(event))
    assert run.complete and len(run.samples) == 1
    record = normalize(
        run.samples[0].model_copy(update={"call_key": "test"}), convention="cache_inside_input"
    )
    assert (record.input_total, record.input_uncached, record.output_total, record.reasoning_output) == (
        312,
        246,
        84,
        24,
    )
    event["usage"]["input_tokens"] = -1
    assert not codex_usage("codex/0.171.0", json.dumps(event)).complete
    assert not codex_usage("codex/0.171.0", "").complete
    with pytest.raises(UnsupportedVersion):
        codex_usage("unknown", "")


def test_codex_run_usage_rejects_trailing_failure_and_broken_line():
    from aegisflow.usage.parser import codex_usage

    final = json.dumps({"type": "turn.completed", "usage": {"input_tokens": 4, "output_tokens": 2}})
    for suffix in ('{"type":"turn.failed"}', "{"):
        run = codex_usage("codex/0.171.0", final + "\n" + suffix)
        assert not run.complete and len(run.samples) == 1


@pytest.mark.parametrize(
    "name", ["ok", "sigint", "http-401", "http-403", "http-429", "http-429-quota", "http-500", "broken"]
)
def test_codex_recorded_usage(name):
    from aegisflow.usage.parser import codex_usage

    text = (FIXTURES / f"codex-0.171.0-{name}.jsonl").read_text()
    run = codex_usage("codex/0.171.0", text)
    assert run.complete is (name == "ok")
    if name == "ok":
        assert len(run.samples) == 1
        c = run.samples[0].counters
        assert (c.input_tokens, c.cache_read, c.output_tokens, c.reasoning_output) == (312, 66, 84, 24)
        assert '"command_execution"' in text
    else:
        assert not run.samples


def test_codex_keeps_reported_usage_without_adding_cumulative_values():
    from aegisflow.usage.parser import codex_usage

    first = {"type": "turn.completed", "usage": {"input_tokens": 101, "output_tokens": 37}}
    final = {"type": "turn.completed", "usage": {"input_tokens": 312, "output_tokens": 84}}
    text = "\n".join(map(json.dumps, (first, final, {"type": "turn.failed"})))
    run = codex_usage("codex/0.171.0", text)
    assert not run.complete and len(run.samples) == 1
    assert run.samples[0].counters.input_tokens == 312
    final["usage"]["input_tokens"] = True
    run = codex_usage("codex/0.171.0", json.dumps(first) + "\n" + json.dumps(final))
    assert not run.complete and run.samples[0].counters.input_tokens == 101


def test_first_refusal_zero_usage_requires_unambiguous_evidence():
    from aegisflow.usage.parser import claude_usage, codex_usage

    usage = dict.fromkeys(
        ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"), 0
    )
    result = {"type": "result", "is_error": True, "usage": usage}
    synthetic = {"type": "assistant", "message": {"model": "<synthetic>"}}

    def encode(events):
        return "\n".join(map(json.dumps, events))

    assert claude_usage(NEW_CLAUDE, encode([synthetic, result]), []).complete
    for changed in ({**usage, "input_tokens": 1}, {}, {**usage, "output_tokens": None}):
        assert not claude_usage(NEW_CLAUDE, encode([{**result, "usage": changed}]), []).complete
    assert not claude_usage(
        NEW_CLAUDE, encode([{"type": "assistant", "message": {"model": "real"}}, result]), []
    ).complete
    assert not claude_usage(NEW_CLAUDE, encode([result]) + "\n{", []).complete
    assert not claude_usage(NEW_CLAUDE, encode([{"type": "tool_result"}, result]), []).complete
    synthetic["message"]["usage"] = {"input_tokens": 1}
    assert not claude_usage(NEW_CLAUDE, encode([synthetic, result]), []).complete
    assert not claude_usage(
        NEW_CLAUDE, encode([result]), _fixture("sigkill", "session").splitlines()
    ).complete
    error = {"type": "error", "message": "Quota exceeded. Check your plan and billing details."}
    events = [{"type": "thread.started"}, {"type": "turn.started"}, error, {"type": "turn.failed"}]
    assert codex_usage(CODEX, encode(events)).complete
    for extra in (
        {"type": "item.completed"},
        {"type": "turn.completed"},
        {"type": "turn.started"},
        {"type": "error", "message": "other"},
    ):
        assert not codex_usage(CODEX, encode(events[:2] + [extra] + events[2:])).complete
    assert not codex_usage(CODEX, encode(events) + "\n{").complete
