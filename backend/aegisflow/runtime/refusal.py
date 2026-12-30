"""Tín hiệu từ chối đã phân loại từ CLI."""

from datetime import UTC, datetime
from math import isfinite
from typing import Literal

from aegisflow.contracts.base import Contract


class Refusal(Contract):
    kind: Literal["quota", "rate_limit", "auth", "model", "unknown"]
    resets_at: datetime | None = None
    source: Literal[
        "claude_rate_limit",
        "claude_429",
        "claude_auth",
        "claude_model",
        "codex_quota",
        "codex_rate_limit",
        "codex_auth",
    ]


def reset_time(value: object) -> datetime | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        if not isfinite(value) or value < 0:
            return None
        return datetime.fromtimestamp(value, UTC)
    except (OverflowError, OSError, ValueError):
        return None
