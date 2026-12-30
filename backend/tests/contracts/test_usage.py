import json
from collections import Counter
from pathlib import Path
from typing import cast

import pytest
from pydantic import ValidationError

from aegisflow.contracts.usage import UsageConflict, UsageRecord, dedupe_usage

FIXTURE = Path(__file__).parents[1] / "fixtures/req071/receipts.json"


def usage(**kwargs):
    return UsageRecord.model_validate(
        {"provider": "claude", "source_namespace": "review", "provider_call_id": "call", **kwargs}
    )


def test_req071_oracle():
    records = [UsageRecord.model_validate(row) for row in json.loads(FIXTURE.read_text())]
    assert len(records) == 61
    assert Counter(record.source_block for record in records) == {
        "adlc-req071-live-receipts": 27,
        "adlc-paired-step-data": 12,
        "adlc-fallback-provider-data": 12,
        "adlc-head-retest-data": 4,
        "adlc-revoke-live-data": 3,
        "adlc-worker-crash-data": 3,
    }
    unique = dedupe_usage(records)
    assert len(unique) == 47
    assert sum(cast(int, u.input_total) for u in unique) == 366_720
    assert sum(cast(int, u.cache_read) for u in unique) == 162_107
    assert sum(cast(int, u.output_total) for u in unique) == 1_942
    assert sum(cast(int, u.tokens_total) for u in unique) == 368_662


def test_normalization_and_roundtrip():
    u = usage(input_uncached=2, cache_read=100, cache_write=10, output_total=4)
    assert u.input_total == 112 and u.tokens_total == 116
    assert UsageRecord.model_validate(u.model_dump()) == u
    assert UsageRecord.model_validate_json(u.model_dump_json()) == u
    assert usage(input_total=50, output_total=5).tokens_total == 55
    assert usage(input_total=50, output_total=5).cache_status == "missing"
    assert usage(output_total=5).tokens_total is None
    interrupted = usage(input_total=2, output_total=3, total_status="partial", usage_status="interrupted")
    assert interrupted.tokens_total is None
    assert UsageRecord.model_validate(interrupted.model_dump()) == interrupted
    assert UsageRecord.model_validate_json(interrupted.model_dump_json()) == interrupted


@pytest.mark.parametrize(
    "kwargs",
    [
        {"input_total": True},
        {"output_total": 1.0},
        {"cache_read": -1},
        {"input_total": 4, "input_uncached": 2, "cache_read": 1, "cache_write": 2},
        {"output_total": 1, "reasoning_output": 2},
        {"input_total": 1, "total_status": "complete"},
        {"cache_status": "complete"},
        {"provider_call_id": None},
    ],
)
def test_invalid(kwargs):
    with pytest.raises(ValidationError):
        usage(**kwargs)


def test_dedupe():
    a = usage(output_total=1, source_block="a")
    b = usage(output_total=1, source_block="b")
    assert dedupe_usage([a, b]) == [a]
    with pytest.raises(UsageConflict):
        dedupe_usage([a, usage(output_total=2)])
    with pytest.raises(ValueError):
        dedupe_usage([usage(counter_mode="delta")])


def test_fixture_allowlist():
    data = json.loads(FIXTURE.read_text())
    allowed = {
        "provider_call_id",
        "source_namespace",
        "source_block",
        "stage_label",
        "run_label",
        "provider",
        "model",
        "adapter_version",
        "input_total",
        "input_uncached",
        "cache_read",
        "cache_write",
        "output_total",
        "reasoning_output",
    }
    assert set().union(*(set(row) for row in data)) == allowed
    for row in data:
        block = row["source_block"]
        expected = allowed - {"adapter_version", "run_label"}
        if block == "adlc-req071-live-receipts":
            expected = (expected - {"input_total"}) | {"adapter_version", "run_label"}
        elif block in {"adlc-paired-step-data", "adlc-fallback-provider-data"}:
            expected = expected | {"run_label"}
        assert set(row) == expected
    assert all(not isinstance(value, (dict, list)) for row in data for value in row.values())
    assert all(s not in FIXTURE.read_text() for s in ("def ", "import", "GET /api"))


def test_namespaces_and_conflict_key():
    a = usage(output_total=1)
    assert len(dedupe_usage([a, usage(source_namespace="other", output_total=2)])) == 2
    assert len(dedupe_usage([a, usage(provider="other", output_total=2)])) == 2
    fallback = usage(provider_call_id=None, adapter_namespace="adapter", adapter_call_key="key")
    assert dedupe_usage([fallback, fallback]) == [fallback]
    with pytest.raises(UsageConflict) as error:
        dedupe_usage([a, usage(output_total=2, source_block="private-panel")])
    assert "private-panel" not in str(error.value)
    with pytest.raises(ValueError):
        dedupe_usage([usage(counter_mode="cumulative")])


def test_openai_cache_and_statuses():
    u = usage(provider="openai", input_total=100, cache_read=60, output_total=5)
    assert u.tokens_total == 105 and u.cache_status == "partial"
    assert usage().total_status == "missing"
    with pytest.raises(ValidationError):
        usage(input_total=1, output_total=2, total_status="partial")


def test_dedupe_conflicts_on_usage_status():
    with pytest.raises(UsageConflict):
        dedupe_usage([usage(usage_status="complete"), usage(usage_status="interrupted")])


@pytest.mark.parametrize("parts", [{"cache_read": 100}, {"cache_read": 30, "cache_write": 30}])
def test_partial_input_parts_cannot_exceed_total(parts):
    with pytest.raises(ValidationError):
        usage(input_total=50, **parts)
    assert usage(input_total=50, cache_read=30, cache_write=20).input_total == 50


@pytest.mark.parametrize("field", ["reported_cost", "derived_cost"])
def test_cost_must_be_finite_and_nonnegative(field):
    for value in ("-0.01", "NaN", "Infinity", "-Infinity"):
        with pytest.raises(ValidationError):
            usage(**{field: value})
    assert getattr(usage(**{field: "0"}), field) == 0
