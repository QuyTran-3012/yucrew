"""Kết quả kiểm ảnh hưởng được lưu trong verify."""

from typing import Literal

from pydantic import Field

from aegisflow.contracts.base import Contract


class ImpactPlace(Contract):
    path: str
    line: int
    name: str
    state: Literal["fixed", "checked", "broken", "unknown"]
    reason: str
    action: Literal["ask_owner", "repair"] | None = None


class ImpactCounts(Contract):
    fixed: int = 0
    checked: int = 0
    broken: int = 0
    unknown: int = 0
    not_checked: int = 0


class ImpactResult(Contract):
    state: Literal["ok", "broken", "not_checked"]
    mode: Literal["map", "without_map"]
    counts: ImpactCounts
    places: tuple[ImpactPlace, ...] = Field(default=(), max_length=100)
    truncated: bool = False
    reasons: tuple[str, ...] = ()
    new_cycles: tuple[tuple[str, ...], ...] = ()
    tests: tuple[str, ...] = ()
    code: Literal["impact_unresolved"] | None = None
