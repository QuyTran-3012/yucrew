"""Đọc và so sánh số liệu chạy thay đổi nhỏ."""

import json
import math
from collections import defaultdict
from datetime import datetime
from fractions import Fraction
from statistics import median
from typing import Literal, cast

from pydantic import Field, ValidationError

from aegisflow.contracts.base import Contract

MAX_EXPORT_BYTES = 50 * 1024 * 1024


class ExportRejected(ValueError):
    """Bản xuất không hợp lệ; không đưa nội dung dòng vào lỗi."""

    def __init__(self, code: str, line: int):
        self.code = code
        self.line = line
        super().__init__(f"export rejected: {code} at line {line}")


class Source(Contract):
    kind: Literal["source"]
    name: str = Field(min_length=1)
    cached_in_input: bool
    checks_digest: str = Field(min_length=1)


class RequestRecord(Contract):
    kind: Literal["request"]
    id: str = Field(min_length=1)
    workflow: str = Field(min_length=1)
    outcome: Literal["succeeded", "failed", "cancelled", "open"]
    first_pass: bool | None
    repair_rounds: int | None = Field(default=None, ge=0)
    equivalence: str | None


class RunRecord(Contract):
    kind: Literal["run"]
    id: str = Field(min_length=1)
    request_id: str | None
    task_request_id: str | None
    stage: str = Field(min_length=1)
    status: str = Field(min_length=1)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    cached_tokens: int | None = Field(default=None, ge=0)


class RunSet(Contract):
    source: Source
    requests: tuple[RequestRecord, ...]
    runs: tuple[RunRecord, ...]
    shared: tuple[str, ...]
    conflicting: tuple[RunRecord, ...]
    shared_runs: tuple[RunRecord, ...] = ()


class Summary(Contract):
    workflow: str
    requests: int
    succeeded: int
    success_rate: float | None
    first_pass_rate: float | None
    median_repair_rounds: float | int | None
    total_tokens: int | None
    known_tokens: int
    requests_without_runs: int
    tokens_per_success: float | None
    median_tokens_per_request: float | None
    p90_tokens_per_request: float | None
    missing_usage_share: float
    missing_cache_share: float


class Pair(Contract):
    equivalence: str
    adlc_request: str
    office_request: str
    conflicting: bool


class OwnerDecision(Contract):
    decision: Literal["continue", "stop", "inconclusive"]
    actor: str = Field(min_length=1)
    at: datetime | None


class DecisionReport(Contract):
    verdict: Literal["continue", "stop", "inconclusive"]
    reasons: tuple[str, ...]
    adlc: Summary
    office: Summary
    pairs: tuple[Pair, ...]
    owner_decision: OwnerDecision | None = None


def _parse[T: Contract](value: dict, model: type[T], line: int) -> T:
    try:
        return model.model_validate(value, strict=True)
    except (ValidationError, TypeError, ValueError) as exc:
        raise ExportRejected("bad_line", line) from exc


def read_export(data: bytes) -> RunSet:
    """Đọc bản xuất NDJSON nghiêm ngặt và loại lượt có liên kết mâu thuẫn."""
    if len(data) > MAX_EXPORT_BYTES:
        raise ExportRejected("too_large", 0)
    lines = data.splitlines()
    if not lines:
        raise ExportRejected("bad_line", 1)
    source_value = _json_line(lines[0], 1)
    if source_value.get("kind") != "source":
        raise ExportRejected("bad_source", 1)
    source = _parse(source_value, Source, 1)
    requests: dict[str, RequestRecord] = {}
    equivalences: set[str] = set()
    run_lines: dict[str, int] = {}
    runs: dict[str, RunRecord] = {}
    conflicting: list[RunRecord] = []
    shared: list[str] = []
    for number, raw in enumerate(lines[1:], 2):
        value = _json_line(raw, number)
        kind = value.get("kind")
        if kind == "request":
            request = _parse(value, RequestRecord, number)
            if request.id in requests:
                if requests[request.id] != request:
                    raise ExportRejected("duplicate_request", number)
                continue
            if request.equivalence and request.equivalence in equivalences:
                raise ExportRejected("duplicate_equivalence", number)
            requests[request.id] = request
            if request.equivalence:
                equivalences.add(request.equivalence)
        elif kind == "run":
            item = _parse(value, RunRecord, number)
            if item.id in runs:
                if runs[item.id] != item:
                    raise ExportRejected("duplicate_run", number)
                continue
            runs[item.id] = item
            run_lines[item.id] = number
            if item.request_id and item.task_request_id and item.request_id != item.task_request_id:
                conflicting.append(item)
            elif item.request_id is None and item.task_request_id is None:
                shared.append(item.id)
        else:
            raise ExportRejected("unknown_kind", number)
    for item in runs.values():
        if any(key is not None and key not in requests for key in (item.request_id, item.task_request_id)):
            raise ExportRejected("unknown_request", run_lines[item.id])
    shared_ids = set(shared)
    accepted = tuple(item for item in runs.values() if item not in conflicting and item.id not in shared_ids)
    return RunSet(
        source=source,
        requests=tuple(requests.values()),
        runs=accepted,
        shared=tuple(shared),
        shared_runs=tuple(runs[key] for key in shared),
        conflicting=tuple(conflicting),
    )


def _json_line(raw: bytes, line: int) -> dict:
    try:
        value = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ExportRejected("bad_line", line) from exc
    if not isinstance(value, dict):
        raise ExportRejected("bad_line", line)
    return value


def _cost(item: RunRecord, cached_in_input: bool) -> int | None:
    if item.input_tokens is None or item.output_tokens is None:
        return None
    if not cached_in_input and item.cached_tokens is None:
        return None
    return item.input_tokens + item.output_tokens + (0 if cached_in_input else item.cached_tokens or 0)


def _summary(runs: RunSet, workflow: str | None, ids: set[str] | None = None) -> Summary:
    requests = tuple(item for item in runs.requests if workflow is None or item.workflow == workflow)
    if ids is not None:
        requests = tuple(item for item in requests if item.id in ids)
    request_ids = {item.id for item in requests}
    related = tuple(item for item in runs.runs if (item.request_id or item.task_request_id) in request_ids)
    outcomes = [item.outcome for item in requests]
    succeeded = outcomes.count("succeeded")
    usage_missing = sum(_cost(item, runs.source.cached_in_input) is None for item in related)
    cache_missing = sum(item.cached_tokens is None for item in related)
    totals: dict[str, int] = defaultdict(int)
    seen: set[str] = set()
    unknown: set[str] = set()
    for item in related:
        key = item.request_id or item.task_request_id
        assert key is not None
        seen.add(key)
        cost = _cost(item, runs.source.cached_in_input)
        if cost is None:
            unknown.add(key)
        else:
            totals[key] += cost
    absent = len(request_ids - seen)
    incomplete = bool(unknown or absent)
    known_tokens = sum(totals.values())
    per_request = [totals[key] for key in request_ids if key in seen and key not in unknown]
    repairs = [item.repair_rounds for item in requests if item.repair_rounds is not None]
    first_pass = [item.first_pass for item in requests]
    known_first_pass = cast(list[bool], first_pass)
    return Summary(
        workflow=workflow or "all",
        requests=len(requests),
        succeeded=succeeded,
        success_rate=succeeded / len(requests) if requests else None,
        first_pass_rate=None
        if any(item is None for item in first_pass)
        else (sum(known_first_pass) / len(known_first_pass) if known_first_pass else None),
        median_repair_rounds=median(repairs) if repairs else None,
        total_tokens=None if incomplete else known_tokens,
        known_tokens=known_tokens,
        requests_without_runs=absent,
        tokens_per_success=known_tokens / succeeded if succeeded and not incomplete else None,
        median_tokens_per_request=median(per_request) if per_request and not incomplete else None,
        p90_tokens_per_request=p90(per_request) if per_request and not incomplete else None,
        missing_usage_share=usage_missing / len(related) if related else 0.0,
        missing_cache_share=cache_missing / len(related) if related else 0.0,
    )


def p90(values: list[int]) -> int | None:
    """Phân vị theo thứ hạng gần nhất."""
    return sorted(values)[math.ceil(Fraction(len(values) * 90, 100)) - 1] if values else None


def summarize(runs: RunSet, *, workflow: str) -> Summary:
    """Tóm tắt; median dùng statistics.median, p90 dùng thứ hạng gần nhất."""
    return _summary(runs, workflow)


def _pairs(adlc: RunSet, office: RunSet) -> tuple[Pair, ...]:
    left = {item.equivalence: item for item in adlc.requests if item.equivalence}
    right = {item.equivalence: item for item in office.requests if item.equivalence}
    conflicts = {
        (side, key)
        for side, group in ((0, adlc.conflicting), (1, office.conflicting))
        for item in group
        for key in (item.request_id, item.task_request_id)
    }
    return tuple(
        Pair(
            equivalence=eq,
            adlc_request=left[eq].id,
            office_request=right[eq].id,
            conflicting=(0, left[eq].id) in conflicts or (1, right[eq].id) in conflicts,
        )
        for eq in sorted(left.keys() & right.keys())
        if left[eq].outcome != "open" and right[eq].outcome != "open"
    )


def compare_small(adlc: RunSet, office: RunSet, *, min_pairs: int = 5) -> DecisionReport:
    """So sánh nhóm nhỏ; thiếu bằng chứng luôn thắng quyết định dừng."""
    pairs = _pairs(adlc, office)
    left = _summary(adlc, None, {pair.adlc_request for pair in pairs})
    right = _summary(office, None, {pair.office_request for pair in pairs})
    reasons: list[str] = []
    if len(pairs) < min_pairs:
        reasons.append("fewer_pairs")
    if any(s.missing_usage_share or s.requests_without_runs for s in (left, right)):
        reasons.append("missing_usage")
    if not left.succeeded or not right.succeeded:
        reasons.append("no_success")
    if adlc.source.checks_digest != office.source.checks_digest:
        reasons.append("different_checks")
    if any(item.conflicting for item in pairs):
        reasons.append("conflicting_runs")
    for name, a, b in (
        ("higher_tokens_per_success", right.tokens_per_success, left.tokens_per_success),
        ("lower_success_rate", left.success_rate, right.success_rate),
    ):
        if a is not None and b is not None and a < b:
            reasons.append(name)
    insufficient = ("fewer_pairs", "missing_usage", "no_success", "different_checks", "conflicting_runs")
    verdict: Literal["continue", "stop", "inconclusive"] = "continue"
    if reasons:
        verdict = "inconclusive" if any(r in reasons for r in insufficient) else "stop"
    return DecisionReport(verdict=verdict, reasons=tuple(reasons), adlc=left, office=right, pairs=pairs)


def with_owner_decision(
    report: DecisionReport, decision: str, actor: str, at: datetime | None
) -> DecisionReport:
    owner = OwnerDecision(
        decision=cast(Literal["continue", "stop", "inconclusive"], decision), actor=actor, at=at
    )
    return report.model_copy(update={"owner_decision": owner})
