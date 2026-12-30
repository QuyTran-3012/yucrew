"""Ghép ca đối chứng và lưu lý do loại."""

from collections.abc import Mapping
from typing import Literal

from pydantic import Field, model_validator

from aegisflow.contracts.base import Contract


class Case(Contract):
    id: str
    workflow: str
    base: str
    acceptance_digest: str
    scope: str
    environment: str
    checks_digest: str


class CohortRun(Contract):
    run_id: str
    case_id: str
    system: str
    kind: Literal["attempt", "repair", "manager", "learn", "other"]
    tokens: int | None = Field(default=None, ge=0)
    cached_tokens: int | None = Field(default=None, ge=0)
    active_seconds: float | None = Field(default=None, ge=0)
    waiting_seconds: float | None = Field(default=None, ge=0)
    model: str | None = None
    cli: str | None = None
    rule: str | None = None
    prompt: str | None = None
    checker: str | None = None


class CaseOutcome(Contract):
    case_id: str
    system: str
    outcome: Literal["succeeded", "failed", "external_unverified", "open"]
    first_pass: bool | None
    repair_rounds: int | None = Field(ge=0)
    base: str
    acceptance_digest: str
    scope: str
    environment: str
    checks_digest: str


class CaseResult(Contract):
    outcome: CaseOutcome
    runs: tuple[CohortRun, ...]
    known_tokens: int
    tokens: int | None


class Exclusion(Contract):
    case: Case
    reasons: tuple[str, ...]


class Pair(Contract):
    case: Case
    left: CaseResult
    right: CaseResult
    version_differences: tuple[str, ...]


class Cohort(Contract):
    planned: dict[str, int]
    pairs: tuple[Pair, ...]
    excluded: tuple[Exclusion, ...]

    @model_validator(mode="after")
    def validate_partition(self) -> "Cohort":
        counts: dict[str, int] = {}
        ids: set[str] = set()
        for item in (*self.pairs, *self.excluded):
            if item.case.id in ids:
                raise ValueError("duplicate case")
            ids.add(item.case.id)
            counts[item.case.workflow] = counts.get(item.case.workflow, 0) + 1
        if counts != {k: v for k, v in self.planned.items() if v}:
            raise ValueError("invalid partition")
        return self


def pair_runs(
    cases: tuple[Case, ...],
    outcomes: tuple[CaseOutcome, ...],
    runs: tuple[CohortRun, ...],
    systems: tuple[str, str],
) -> Cohort:
    if len(set(systems)) != 2 or len({c.id for c in cases}) != len(cases):
        raise ValueError("duplicate case or system")
    ids = {c.id for c in cases}
    if any(x.case_id not in ids or x.system not in systems for x in (*outcomes, *runs)):
        raise ValueError("unknown case or system")
    by_outcome: dict[tuple[str, str], CaseOutcome] = {}
    for outcome in outcomes:
        key = (outcome.case_id, outcome.system)
        if key in by_outcome:
            raise ValueError("duplicate outcome")
        by_outcome[key] = outcome
    unique: dict[str, CohortRun] = {}
    conflicts: set[str] = set()
    for run in runs:
        previous = unique.get(run.run_id)
        if previous is not None and previous != run:
            conflicts.update((previous.case_id, run.case_id))
        else:
            unique[run.run_id] = run
    planned: dict[str, int] = {}
    pairs: list[Pair] = []
    excluded: list[Exclusion] = []
    for case in cases:
        planned[case.workflow] = planned.get(case.workflow, 0) + 1
        reasons: list[str] = []
        results: list[CaseResult] = []
        for side, system in zip(("left", "right"), systems, strict=True):
            outcome = by_outcome.get((case.id, system))
            if outcome is None:
                reasons.append(f"missing_{side}")
                continue
            if outcome.outcome == "open":
                reasons.append(f"{side}:not_finished")
            for key in ("base", "acceptance_digest", "scope", "environment", "checks_digest"):
                if getattr(outcome, key) != getattr(case, key):
                    reasons.append(f"{side}:{key}")
            selected = tuple(r for r in unique.values() if r.case_id == case.id and r.system == system)
            known = sum(r.tokens for r in selected if r.tokens is not None)
            results.append(
                CaseResult(
                    outcome=outcome,
                    runs=selected,
                    known_tokens=known,
                    tokens=known if selected and all(r.tokens is not None for r in selected) else None,
                )
            )
        if case.id in conflicts:
            reasons.append("duplicate_run")
        if reasons:
            excluded.append(Exclusion(case=case, reasons=tuple(reasons)))
        else:
            left, right = results
            differences = tuple(
                key
                for key in ("model", "cli", "rule", "prompt", "checker")
                if {getattr(r, key) for r in left.runs} != {getattr(r, key) for r in right.runs}
            )
            pairs.append(Pair(case=case, left=left, right=right, version_differences=differences))
    return Cohort(planned=planned, pairs=tuple(pairs), excluded=tuple(excluded))


def pair_sessions(
    left: CaseResult,
    right: CaseResult,
    left_session: Mapping[str, str | None],
    right_session: Mapping[str, str | None],
) -> tuple[CaseResult, CaseResult] | tuple[str, ...]:
    if left.outcome.case_id != right.outcome.case_id:
        return ("case",)
    reasons = tuple(
        key
        for key in ("failure", "snapshot", "cli", "limits")
        if left_session.get(key) is None or left_session.get(key) != right_session.get(key)
    )
    return reasons if reasons else (left, right)
