"""Điều kiện bảo vệ nhánh để merge."""

from collections.abc import Mapping
from typing import Literal

from aegisflow.contracts.base import Contract
from aegisflow.delivery.github_api import PullInfo


class Protection(Contract):
    required: tuple[str, ...]
    strict: bool
    bypassable: bool
    merge_queue: bool
    readable: bool


def merge_blockers(
    protection: Protection,
    states: Mapping[str, Literal["success", "pending", "failure"]],
    pull: PullInfo,
    *,
    head_sha: str,
    base_branch: str,
) -> tuple[str, ...]:
    reasons = []
    if not protection.readable:
        reasons.append("protection_unreadable")
    if not protection.required:
        reasons.append("protection_missing")
    if protection.bypassable:
        reasons.append("protection_bypassable")
    if protection.merge_queue:
        reasons.append("merge_queue_unsupported")
    if not protection.strict:
        reasons.append("branch_not_strict")
    for name in protection.required:
        state = states.get(name)
        if state == "success":
            continue
        kind = {None: "missing", "pending": "pending", "failure": "failed"}.get(state, "failed")
        safe = name if len(name) <= 100 and all(32 <= ord(c) <= 126 for c in name) else "invalid_name"
        reasons.append(f"check_{kind}:{safe}")
    if pull.state != "open":
        reasons.append("pull_closed")
    if pull.merged:
        reasons.append("pull_merged")
    if pull.head_sha != head_sha:
        reasons.append("head_changed")
    if pull.base_ref != base_branch:
        reasons.append("base_branch_changed")
    return tuple(reasons)
