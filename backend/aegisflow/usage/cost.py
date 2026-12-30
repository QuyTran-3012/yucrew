from collections.abc import Iterable, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any

from pydantic import Field, field_validator

from aegisflow.contracts.base import Contract, Id
from aegisflow.contracts.usage import UsageRecord

Rate = Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]


class Tariff(Contract):
    provider: Id
    model: Id
    revision: Id
    effective_from: datetime
    currency: Id
    input: Rate
    cache_read: Rate
    cache_write: Rate
    output: Rate

    @field_validator("input", "cache_read", "cache_write", "output", mode="before")
    @classmethod
    def reject_float(cls, value: Any) -> Any:
        if isinstance(value, float):
            raise ValueError("float rates are not supported")
        return value


class Cost(Contract):
    amount: Rate
    currency: Id
    revision: Id


def price(record: UsageRecord, tariffs: Sequence[Tariff]) -> Cost | None:
    if record.observed_at is None or record.total_status != "complete":
        return None
    eligible = [
        tariff
        for tariff in tariffs
        if tariff.provider == record.provider
        and tariff.model == record.model
        and tariff.effective_from <= record.observed_at
    ]
    if not eligible:
        return None
    tariff = max(eligible, key=lambda item: (item.effective_from, item.revision))
    if record.input_total is None or record.output_total is None:
        return None
    if (record.cache_read is None and tariff.cache_read != tariff.input) or (
        record.cache_write is None and tariff.cache_write != tariff.input
    ):
        return None
    cache_read = record.cache_read if record.cache_read is not None else 0
    cache_write = record.cache_write if record.cache_write is not None else 0
    uncached = record.input_total - cache_read - cache_write
    amount = (
        uncached * tariff.input
        + cache_read * tariff.cache_read
        + cache_write * tariff.cache_write
        + record.output_total * tariff.output
    ) / Decimal("1000000")
    return Cost(amount=amount, currency=tariff.currency, revision=tariff.revision)


def total(costs: Iterable[Cost]) -> dict[str, Decimal]:
    result: dict[str, Decimal] = {}
    for cost in costs:
        result[cost.currency] = result.get(cost.currency, Decimal("0")) + cost.amount
    return result
