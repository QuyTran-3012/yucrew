from datetime import UTC, datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError

from aegisflow.contracts.usage import UsageRecord
from aegisflow.usage.cost import Tariff, price, total

TIME = datetime(2026, 1, 1, tzinfo=UTC)
LATER = datetime(2026, 2, 1, tzinfo=UTC)


def tariff(
    revision="v1", effective_from=TIME, currency="USD", input="2", cache_read="1", cache_write="3", output="4"
):
    return Tariff.model_validate(
        dict(
            provider="p",
            model="m",
            revision=revision,
            effective_from=effective_from,
            currency=currency,
            input=input,
            cache_read=cache_read,
            cache_write=cache_write,
            output=output,
        )
    )


def record(**kwargs):
    values = dict(
        provider="p",
        source_namespace="s",
        provider_call_id="c",
        model="m",
        observed_at=TIME,
        input_uncached=100,
        cache_read=20,
        cache_write=10,
        output_total=50,
    )
    values.update(kwargs)
    return UsageRecord.model_validate(values)


def test_tariff_time_and_exact_price():
    old = tariff()
    new = tariff("v2", LATER, input="9")
    result = price(record(), [old, new])
    assert result is not None
    assert result.amount == Decimal("0.00045") and result.revision == "v1"
    later = price(record(observed_at=LATER), [old, new])
    assert later is not None and later.revision == "v2"
    assert price(record(observed_at=None), [old]) is None
    assert price(record(), [new]) is None


def test_missing_cache_and_incomplete():
    missing = record(input_uncached=None, cache_read=None, cache_write=None, input_total=130)
    assert price(missing, [tariff()]) is None
    result = price(missing, [tariff(cache_read="2", cache_write="2")])
    assert result is not None and result.amount == Decimal("0.00046")
    assert price(record(output_total=None), [tariff()]) is None
    with pytest.raises(ValidationError):
        Tariff.model_validate({**tariff().model_dump(), "input": 1.5})


def test_currency_totals_and_three_receipts():
    usd = price(record(), [tariff()])
    vnd = price(record(), [tariff(currency="VND")])
    assert usd is not None and vnd is not None
    child1 = price(record(input_uncached=10, cache_read=0, cache_write=0, output_total=5), [tariff()])
    child2 = price(record(input_uncached=20, cache_read=0, cache_write=0, output_total=10), [tariff()])
    assert child1 is not None and child2 is not None
    assert total([usd, child1, child2, vnd]) == {"USD": Decimal("0.00057"), "VND": Decimal("0.00045")}
