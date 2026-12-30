from collections.abc import Iterable
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from aegisflow.contracts.base import Contract, Counter, Id, Sha256

Status = Literal["missing", "partial", "complete"]
Cost = Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]


class UsageRecord(Contract):
    usage_id: Id | None = None
    provider: Id
    source_namespace: Id | None = None
    provider_call_id: Id | None = None
    adapter_namespace: Id | None = None
    adapter_call_key: Id | None = None
    project_id: Id | None = None
    request_id: Id | None = None
    task_id: Id | None = None
    stage_run_id: Id | None = None
    attempt_id: Id | None = None
    generation: Counter | None = None
    model: Id | None = None
    cli: Id | None = None
    adapter_version: Id | None = None
    source_event_id: Id | None = None
    source_block: Id | None = None
    stage_label: Id | None = None
    run_label: Id | None = None
    raw_receipt_digest: Sha256 | None = None
    counter_mode: Literal["delta", "cumulative", "final"] = "final"
    parser_version: Id | None = None
    input_total: Counter | None = None
    input_uncached: Counter | None = None
    cache_read: Counter | None = None
    cache_write: Counter | None = None
    output_total: Counter | None = None
    reasoning_output: Counter | None = None
    total_status: Status | None = None
    cache_status: Status | None = None
    usage_status: Id | None = None
    observed_at: datetime | None = None
    finalized_at: datetime | None = None
    price_version: Id | None = None
    reported_cost: Cost | None = None
    derived_cost: Cost | None = None

    @model_validator(mode="after")
    def normalize(self) -> Self:
        if not (
            (self.provider_call_id and self.source_namespace)
            or (self.adapter_call_key and self.adapter_namespace)
        ):
            raise ValueError("a namespaced call identity is required")
        parts = (self.input_uncached, self.cache_read, self.cache_write)
        total = sum(v for v in parts if v is not None)
        if self.input_total is not None and total > self.input_total:
            raise ValueError("known input parts exceed input_total")
        if all(v is not None for v in parts):
            if self.input_total is None:
                object.__setattr__(self, "input_total", total)
            elif self.input_total != total:
                raise ValueError("input breakdown does not match input_total")
        if (
            self.reasoning_output is not None
            and self.output_total is not None
            and self.reasoning_output > self.output_total
        ):
            raise ValueError("reasoning exceeds output")

        def status(a: object, b: object) -> Status:
            return (
                "complete"
                if a is not None and b is not None
                else "missing"
                if a is None and b is None
                else "partial"
            )

        total_status = status(self.input_total, self.output_total)
        cache_status = status(self.cache_read, self.cache_write)
        if self.total_status is not None and self.total_status != total_status:
            if not (
                total_status == "complete"
                and self.total_status == "partial"
                and self.usage_status == "interrupted"
            ):
                raise ValueError("total status contradicts counters")
        else:
            object.__setattr__(self, "total_status", total_status)
        if self.cache_status is not None and self.cache_status != cache_status:
            raise ValueError("cache status contradicts counters")
        object.__setattr__(self, "cache_status", cache_status)
        return self

    @property
    def tokens_total(self) -> int | None:
        if self.total_status != "complete" or self.input_total is None or self.output_total is None:
            return None
        return self.input_total + self.output_total


class UsageConflict(ValueError):
    pass


def dedupe_usage(records: Iterable[UsageRecord]) -> list[UsageRecord]:
    seen: dict[tuple[str, ...], UsageRecord] = {}
    fields = (
        "input_total",
        "input_uncached",
        "cache_read",
        "cache_write",
        "output_total",
        "reasoning_output",
        "total_status",
        "cache_status",
        "usage_status",
    )
    for record in records:
        if record.counter_mode != "final":
            raise ValueError("dedupe requires final records")
        if record.provider_call_id and record.source_namespace:
            key = (record.provider, record.source_namespace, record.provider_call_id)
        else:
            assert record.adapter_namespace and record.adapter_call_key
            key = (record.adapter_namespace, record.adapter_call_key)
        if key in seen:
            if any(getattr(seen[key], name) != getattr(record, name) for name in fields):
                raise UsageConflict(str(key))
        else:
            seen[key] = record
    return list(seen.values())
