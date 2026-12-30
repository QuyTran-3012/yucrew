"""Thống kê lịch sử AI Office và đối chứng riêng."""

from fractions import Fraction
from statistics import median
from typing import Literal

from aegisflow.contracts.base import Contract
from aegisflow.delivery.decision import RunSet, Summary, _cost, p90, summarize
from aegisflow.evaluation.cohort import CaseResult, Cohort, Pair


class WorkflowHistory(Contract):
    workflow: str
    summary: Summary


class Shared(Contract):
    count: int
    tokens: int | None


class GroupStats(Contract):
    planned: int
    compared: int
    succeeded: int
    success_rate: float | None
    first_pass_rate: float | None
    median_repair_rounds: float | None
    median_tokens_per_case: float | None
    p90_tokens_per_case: float | None
    total_tokens: int | None
    tokens_per_success: float | None
    missing_usage_share: float | None
    missing_cache_share: float | None
    median_active_seconds: float | None
    median_waiting_seconds: float | None


class WorkflowComparison(Contract):
    workflow: str
    left: GroupStats
    right: GroupStats
    verdict: Literal["better", "worse", "inconclusive"]
    reasons: tuple[str, ...]


class Comparison(Contract):
    history: tuple[WorkflowHistory, ...]
    workflows: tuple[WorkflowComparison, ...]
    overall: WorkflowComparison
    shared: Shared
    conflicting_run_count: int


def _stats(results: tuple[CaseResult, ...], planned: int) -> GroupStats:
    count = len(results)
    successes = sum(r.outcome.outcome == "succeeded" for r in results)
    tokens = [r.tokens for r in results if r.tokens is not None]
    total = sum(tokens) if count and len(tokens) == count else None
    runs = tuple(run for result in results for run in result.runs)

    def med(values: list[float | int | None]) -> float | None:
        known = [v for v in values if v is not None]
        return float(median(known)) if known and len(known) == len(values) else None

    first = [r.outcome.first_pass for r in results]
    return GroupStats(
        planned=planned,
        compared=count,
        succeeded=successes,
        success_rate=successes / count if count else None,
        first_pass_rate=sum(v is True for v in first) / count
        if count and all(v is not None for v in first)
        else None,
        median_repair_rounds=med([r.outcome.repair_rounds for r in results]),
        median_tokens_per_case=med([r.tokens for r in results]),
        p90_tokens_per_case=p90(tokens) if total is not None else None,
        total_tokens=total,
        tokens_per_success=total / successes if total is not None and successes else None,
        missing_usage_share=sum(r.tokens is None for r in results) / count if count else None,
        missing_cache_share=sum(r.cached_tokens is None for r in runs) / len(runs)
        if runs and all(r.runs for r in results)
        else None,
        median_active_seconds=med(
            [
                sum(x.active_seconds for x in r.runs if x.active_seconds is not None)
                if r.runs and all(x.active_seconds is not None for x in r.runs)
                else None
                for r in results
            ]
        ),
        median_waiting_seconds=med(
            [
                sum(x.waiting_seconds for x in r.runs if x.waiting_seconds is not None)
                if r.runs and all(x.waiting_seconds is not None for x in r.runs)
                else None
                for r in results
            ]
        ),
    )


def _compare(workflow: str, pairs: tuple[Pair, ...], planned: int) -> WorkflowComparison:
    left = _stats(tuple(p.left for p in pairs), planned)
    right = _stats(tuple(p.right for p in pairs), planned)
    reasons: list[str] = []
    if not planned or len(pairs) != planned:
        reasons.append("fewer_pairs")
    if left.total_tokens is None or right.total_tokens is None:
        reasons.append("missing_usage")
    if not left.succeeded or not right.succeeded:
        reasons.append("no_success")
    verdict: Literal["better", "worse", "inconclusive"] = "inconclusive"
    if not reasons and left.total_tokens is not None and right.total_tokens is not None:
        lc = Fraction(left.total_tokens, left.succeeded)
        rc = Fraction(right.total_tokens, right.succeeded)
        ls = Fraction(left.succeeded, left.compared)
        rs = Fraction(right.succeeded, right.compared)
        if lc > rc:
            reasons.append("higher_tokens_per_success")
        if ls < rs:
            reasons.append("lower_success_rate")
        if reasons:
            reasons.append("stop_expansion")
            verdict = "worse"
        elif lc < rc or ls > rs:
            verdict = "better"
        else:
            reasons.append("no_difference")
    return WorkflowComparison(
        workflow=workflow, left=left, right=right, verdict=verdict, reasons=tuple(reasons)
    )


def summarize_office(export: RunSet, cohort: Cohort) -> Comparison:
    history = tuple(
        WorkflowHistory(workflow=w, summary=summarize(export, workflow=w))
        for w in sorted({r.workflow for r in export.requests})
    )
    workflows = tuple(
        _compare(w, tuple(p for p in cohort.pairs if p.case.workflow == w), n)
        for w, n in sorted(cohort.planned.items())
    )
    overall = _compare("overall", cohort.pairs, sum(cohort.planned.values()))
    if overall.verdict == "better" and any(w.verdict == "worse" for w in workflows):
        overall = overall.model_copy(
            update={"verdict": "worse", "reasons": ("workflow_worse", "stop_expansion")}
        )
    history_reasons = tuple(
        (["history:conflicting_runs"] if export.conflicting else [])
        + (["history:missing_usage"] if any(h.summary.total_tokens is None for h in history) else [])
    )
    overall = overall.model_copy(update={"reasons": (*overall.reasons, *history_reasons)})
    costs = tuple(_cost(run, export.source.cached_in_input) for run in export.shared_runs)
    return Comparison(
        history=history,
        workflows=workflows,
        overall=overall,
        shared=Shared(
            count=len(export.shared),
            tokens=sum(c for c in costs if c is not None)
            if len(costs) == len(export.shared) and all(c is not None for c in costs)
            else None,
        ),
        conflicting_run_count=len(export.conflicting),
    )
