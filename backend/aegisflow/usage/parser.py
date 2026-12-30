import hashlib
import json
from collections.abc import Iterable, Mapping
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from aegisflow.contracts.base import Contract, Counter, Id, Sha256, canonical_json
from aegisflow.contracts.usage import Cost


class UnsupportedVersion(ValueError):
    def __init__(self) -> None:
        super().__init__("unsupported_version")


class UsageCounters(Contract):
    input_tokens: Counter | None = None
    cache_read: Counter | None = None
    cache_write: Counter | None = None
    output_tokens: Counter | None = None
    reasoning_output: Counter | None = None


class UsageSample(Contract):
    provider: Id
    adapter_version: Id
    mode: Literal["final", "delta"]
    call_key: Id | None = None
    source_event_id: Id | None = None
    model: Id | None = None
    counters: UsageCounters
    reported_cost: Cost | None = None
    observed_at: datetime | None = None
    raw_digest: Sha256


_VERSIONS = {
    "claude/2.1.319": ("claude", "result", "final", "cache_read_input_tokens", "cache_creation_input_tokens"),
    "claude/2.1.332": ("claude", "result", "final", "cache_read_input_tokens", "cache_creation_input_tokens"),
    "codex/0.171.0": ("openai", "turn.completed", "delta", "cached_input_tokens", None),
    "codex/0.167.0": ("openai", "turn.completed", "delta", "cached_input_tokens", None),
}


def supports(adapter_version: str) -> bool:
    return adapter_version in _VERSIONS


def _identifier(value: Any) -> str | None:
    return value if isinstance(value, str) and value and value == value.strip() else None


def parse_receipt(
    adapter_version: str, event: Mapping[str, Any], *, call_id: str | None = None
) -> UsageSample | None:
    """Dùng session_id/uuid của Claude hoặc thread_id/turn_id của Codex; thiếu thì dùng call_id."""
    if adapter_version not in _VERSIONS:
        raise UnsupportedVersion()
    provider, event_type, mode, read_field, write_field = _VERSIONS[adapter_version]
    usage = event.get("usage")
    if event.get("type") != event_type or not isinstance(usage, Mapping):
        return None
    fields = {
        "input_tokens": "input_tokens",
        "cache_read": read_field,
        "cache_write": write_field,
        "output_tokens": "output_tokens",
        "reasoning_output": "reasoning_output_tokens" if provider == "openai" else None,
    }
    counters: dict[str, int | None] = {}
    for name, field in fields.items():
        value = usage.get(field) if field else None
        if value is not None and (type(value) is not int or value < 0):
            raise ValueError("invalid_counter")
        counters[name] = value
    if not any(value is not None for value in counters.values()):
        return None
    first = _identifier(event.get("session_id" if provider == "claude" else "thread_id"))
    second = _identifier(event.get("uuid" if provider == "claude" else "turn_id"))
    call_key = f"{first}/{second}" if first and second else call_id
    cost = event.get("total_cost_usd") if provider == "claude" else None
    if cost is not None:
        try:
            if isinstance(cost, bool) or not isinstance(cost, (int, float, Decimal)):
                raise ValueError
            cost = Decimal(str(cost))
            if not cost.is_finite() or cost < 0:
                raise ValueError
        except (ValueError, InvalidOperation):
            raise ValueError("invalid_cost") from None
    try:
        digest = hashlib.sha256(canonical_json(dict(event))).hexdigest()
    except (TypeError, ValueError):
        raise ValueError("invalid_event") from None
    return UsageSample(
        provider=provider,
        adapter_version=adapter_version,
        mode=mode,  # type: ignore[arg-type]
        call_key=call_key,
        source_event_id=second,
        model=_identifier(event.get("model")),
        counters=UsageCounters(**counters),
        reported_cost=cost,
        raw_digest=digest,
    )


def parse_lines(
    adapter_version: str, text: str, *, call_id: str | None = None
) -> tuple[tuple[UsageSample, ...], int]:
    if adapter_version not in _VERSIONS:
        raise UnsupportedVersion()
    # Lượt delta thiếu ID dùng call_id kèm số thứ tự, nếu không các lượt sau sẽ bị coi là trùng.
    delta = _VERSIONS[adapter_version][2] == "delta"
    samples: list[UsageSample] = []
    skipped = 0
    for line in text.split("\n"):  # splitlines cắt cả ở U+2028 trong chuỗi JSON
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError:
            skipped += 1
            continue
        if not isinstance(event, dict):
            skipped += 1
            continue
        key = f"{call_id}/{len(samples) + 1}" if call_id and delta else call_id
        sample = parse_receipt(adapter_version, event, call_id=key)
        if sample is not None:
            samples.append(sample)
    return tuple(samples), skipped


class RunUsage(Contract):
    samples: tuple[UsageSample, ...]
    complete: bool


def _session_usage(adapter_version: str, lines: Iterable[str]) -> tuple[tuple[UsageSample, ...], bool]:
    if adapter_version not in _VERSIONS or _VERSIONS[adapter_version][0] != "claude":
        raise UnsupportedVersion()
    samples: dict[str, UsageSample] = {}
    invalid = False
    for line in lines:
        if len(line) > 8 * 1024 * 1024:
            continue
        try:
            if len(line.encode("utf-8")) > 8 * 1024 * 1024:
                continue
            event = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        if not isinstance(event, dict) or event.get("type") != "assistant" or event.get("isApiErrorMessage"):
            continue
        message = event.get("message")
        if not isinstance(message, dict):
            continue
        session_id, message_id = _identifier(event.get("sessionId")), _identifier(message.get("id"))
        receipt = {
            "type": "result",
            "session_id": session_id,
            "uuid": message_id,
            "usage": message.get("usage"),
            "model": message.get("model"),
        }
        try:
            sample = parse_receipt(adapter_version, receipt)
        except ValueError:
            invalid = True
            continue
        if not session_id or not message_id or sample is None:
            continue
        if not any(value for value in sample.counters.model_dump().values()):
            continue
        sample = sample.model_copy(update={"mode": "delta"})
        key = f"{session_id}/{message_id}"
        previous = samples.get(key)
        if previous is None or (sample.counters.output_tokens or 0) > (previous.counters.output_tokens or 0):
            samples[key] = sample
    return tuple(samples.values()), invalid


def parse_session(adapter_version: str, lines: Iterable[str]) -> tuple[UsageSample, ...]:
    return _session_usage(adapter_version, lines)[0]


def claude_usage(adapter_version: str, stdout: str, session_lines: Iterable[str]) -> RunUsage:
    session_lines = tuple(session_lines)
    samples, invalid = _session_usage(adapter_version, session_lines)
    zero_safe = not samples
    for line in session_lines:
        try:
            event = json.loads(line)
            if not isinstance(event, dict) or (
                event.get("type") == "assistant" and not event.get("isApiErrorMessage")
            ):
                zero_safe = False
        except (ValueError, UnicodeError):
            zero_safe = False
    zero_result = False
    results: list[UsageSample | None] = []
    for line in stdout.split("\n"):
        try:
            event = json.loads(line)
        except ValueError:
            if line.strip():
                zero_safe = False
            continue
        if not isinstance(event, dict):
            zero_safe = False
            continue
        if event.get("type") not in ("system", "rate_limit_event", "assistant", "result"):
            zero_safe = False
        message = event.get("message")
        if event.get("type") == "assistant" and (
            not isinstance(message, dict) or message.get("model") != "<synthetic>"
        ):
            zero_safe = False
        usage = message.get("usage") if isinstance(message, dict) else event.get("usage")
        if isinstance(usage, dict):
            try:
                parse_receipt(adapter_version, {"type": "result", "usage": usage})
            except ValueError:
                invalid = True
            if event.get("type") == "assistant" and any(
                type(value) is not int or value != 0
                for key, value in usage.items()
                if key.endswith("_tokens")
            ):
                zero_safe = False
        if event.get("type") == "result":
            raw = event.get("usage")
            fields = (
                "input_tokens",
                "output_tokens",
                "cache_read_input_tokens",
                "cache_creation_input_tokens",
            )
            zero_result = (
                event.get("is_error") is True
                and isinstance(raw, dict)
                and all(type(raw.get(k)) is int and raw[k] == 0 for k in fields)
                and all(type(v) is int and v == 0 for k, v in raw.items() if k.endswith("_tokens"))
            )
            try:
                sample = parse_receipt(adapter_version, event)
            except ValueError:
                invalid = True
                sample = None
            results.append(
                sample if event.get("subtype") == "success" and event.get("is_error") is False else None
            )
    if not invalid and zero_safe and len(results) == 1 and zero_result:
        return RunUsage(samples=(), complete=True)
    if not invalid and len(results) == 1 and results[0] is not None:
        return RunUsage(samples=(results[0],), complete=True)
    return RunUsage(samples=samples, complete=False)


def codex_usage(adapter_version: str, stdout: str) -> RunUsage:
    from aegisflow.runtime.codex_events import codex_refusal

    if adapter_version not in _VERSIONS or _VERSIONS[adapter_version][0] != "openai":
        raise UnsupportedVersion()
    samples: list[UsageSample] = []
    invalid = False
    events: list[dict[str, Any]] = []
    terminal = None
    for line in stdout.split("\n"):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError:
            invalid = True
            continue
        if not isinstance(event, dict):
            invalid = True
            continue
        events.append(event)
        kind = event.get("type")
        if kind in ("error", "turn.failed"):
            invalid = True
        if kind == "turn.completed":
            terminal = kind
            try:
                sample = parse_receipt(adapter_version, event)
            except ValueError:
                invalid = True
                continue
            if sample is None:
                invalid = True
            else:
                samples.append(sample)
        elif kind in ("turn.started", "turn.failed"):
            terminal = kind
    if (
        not samples
        and len(events) == 4
        and [event.get("type") for event in events]
        == ["thread.started", "turn.started", "error", "turn.failed"]
        and codex_refusal(json.dumps(events[2]).encode()) is not None
        and ("error" not in events[3] or events[3]["error"] == {"message": events[2].get("message")})
        and all("usage" not in event for event in events)
        and len([line for line in stdout.split("\n") if line.strip()]) == 4
    ):
        return RunUsage(samples=(), complete=True)
    # Mỗi turn.completed là tổng của một lượt; nhiều tổng không xác định được cách cộng.
    complete = (
        not invalid
        and terminal == "turn.completed"
        and len(samples) == 1
        and samples[0].counters.input_tokens is not None
        and samples[0].counters.output_tokens is not None
    )
    return RunUsage(samples=(samples[-1],) if samples else (), complete=complete)
