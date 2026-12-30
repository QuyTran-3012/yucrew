from typing import Literal

from aegisflow.contracts.usage import UsageRecord
from aegisflow.usage.parser import UsageSample


def normalize(
    sample: UsageSample, *, convention: Literal["cache_outside_input", "cache_inside_input"]
) -> UsageRecord:
    counters = sample.counters
    if convention == "cache_outside_input":
        parts = (counters.input_tokens, counters.cache_read, counters.cache_write)
        input_total = (
            sum(value for value in parts if value is not None)
            if all(value is not None for value in parts)
            else None
        )
        uncached = counters.input_tokens
    elif convention == "cache_inside_input":
        input_total = counters.input_tokens
        if input_total is not None and counters.cache_read is not None:
            if counters.cache_read > input_total:
                raise ValueError("invalid_cache")
            uncached = input_total - counters.cache_read
        else:
            uncached = None
    else:
        raise ValueError("invalid_convention")
    if sample.call_key is None:
        raise ValueError("missing_call_key")
    return UsageRecord(
        provider=sample.provider,
        adapter_namespace=sample.adapter_version,
        adapter_call_key=sample.call_key,
        adapter_version=sample.adapter_version,
        counter_mode=sample.mode,
        source_event_id=sample.source_event_id,
        model=sample.model,
        raw_receipt_digest=sample.raw_digest,
        input_total=input_total,
        input_uncached=uncached,
        cache_read=counters.cache_read,
        cache_write=counters.cache_write,
        output_total=counters.output_tokens,
        reasoning_output=counters.reasoning_output,
        reported_cost=sample.reported_cost,
        observed_at=sample.observed_at,
    )
