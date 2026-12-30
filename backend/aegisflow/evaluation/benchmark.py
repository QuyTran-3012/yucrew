"""Chấm điểm theo bằng chứng, độc lập với quyết định chặn."""

from fractions import Fraction
from hashlib import sha256
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from aegisflow.contracts.base import Contract
from aegisflow.orchestration.registry import read_yaml


class Criterion(Contract):
    id: str
    weight: int = Field(gt=0)
    description: str = Field(min_length=1)


class Rubric(Contract):
    criteria: tuple[Criterion, ...]

    @model_validator(mode="after")
    def validate_weights(self) -> "Rubric":
        if sum(c.weight for c in self.criteria) != 100 or len({c.id for c in self.criteria}) != len(
            self.criteria
        ):
            raise ValueError("invalid rubric")
        return self


def load_rubric(path: Path) -> Rubric:
    data = path.read_bytes()
    if path.name == "1.yaml" and path.parent.name == "run-100":
        if sha256(data).hexdigest() != "ba59f2e89712e51fbe5ca6f89ef6dc3514265785a219cca3a74a63d90b9e0581":
            raise ValueError("released rubric changed")
    return Rubric.model_validate(read_yaml(path.parent, path.name))


class Assertion(Contract):
    id: str
    criterion: str
    status: Literal["passed", "failed", "not_measured", "not_applicable"]
    evidence_id: str | None = None
    reason: str | None = None
    stage: str
    required: bool = True


class Evidence(Contract):
    id: str
    head: str
    attempt: str
    case_version: str


class Run(Contract):
    head: str
    attempt: str
    case_version: str
    assertions: tuple[Assertion, ...]
    blocking_facts: tuple[
        Literal[
            "stale_head", "missing_permission", "stale_approval", "missing_required_check", "security_failed"
        ],
        ...,
    ] = ()
    tokens: int | None = Field(default=None, ge=0)
    checks_digest: str | None = None
    case_set: str | None = None


class CriterionScore(Contract):
    criterion: str
    maximum: Fraction
    reached: Fraction
    upper: Fraction
    not_measured: Fraction
    evidence_ids: tuple[str, ...]
    reasons: tuple[str, ...]


class PlannedAssertion(Contract):
    id: str
    criterion: str
    required: bool


class PlannedExclusion(Contract):
    id: str
    reason: str = Field(min_length=1)


class StagePlan(Contract):
    stage: str
    assertions: tuple[PlannedAssertion, ...]
    not_applicable: tuple[PlannedExclusion, ...] = ()


class ScorePlan(Contract):
    stages: tuple[StagePlan, ...]


Verdict = Literal["blocked", "failed", "incomplete", "passed"]


class StageCard(Contract):
    stage: str
    criteria: tuple[CriterionScore, ...]
    lower: Fraction
    upper: Fraction
    blocking_facts: tuple[str, ...]
    verdict: Verdict
    evidence_ids: tuple[str, ...]
    reasons: tuple[str, ...]


class Scorecard(Contract):
    stages: tuple[StageCard, ...]
    scored: int
    applicable: int
    lower: Fraction | None
    upper: Fraction | None
    verdict: Verdict
    blocking_facts: tuple[str, ...]
    tokens: int | None
    checks_digest: str | None
    case_set: str | None


def score(run: Run | None, rubric: Rubric, evidence: tuple[Evidence, ...], plan: ScorePlan) -> Scorecard:
    weights = {c.id: c.weight for c in rubric.criteria}
    planned: dict[str, tuple[str, PlannedAssertion]] = {}
    if not plan.stages or len({s.stage for s in plan.stages}) != len(plan.stages):
        raise ValueError("invalid plan")
    for stage in plan.stages:
        exclusions = {e.id for e in stage.not_applicable}
        if len(exclusions) != len(stage.not_applicable):
            raise ValueError("invalid plan")
        if {a.criterion for a in stage.assertions} != set(weights):
            raise ValueError("invalid plan")
        if not exclusions <= {a.id for a in stage.assertions} or not any(
            a.id not in exclusions for a in stage.assertions
        ):
            raise ValueError("invalid plan")
        for item in stage.assertions:
            if item.id in planned:
                raise ValueError("invalid plan")
            planned[item.id] = (stage.stage, item)
    items = run.assertions if run else ()
    reported = {a.id: a for a in items}
    if len(reported) != len(items):
        raise ValueError("invalid assertions")
    for item in items:
        expected = planned.get(item.id)
        if expected is None or (item.stage, item.criterion) != (expected[0], expected[1].criterion):
            raise ValueError("invalid assertions")
    receipts = {e.id: e for e in evidence}
    if len(receipts) != len(evidence):
        raise ValueError("duplicate evidence")
    cards: list[StageCard] = []
    priority: dict[Verdict, int] = {"passed": 0, "incomplete": 1, "failed": 2, "blocked": 3}
    for stage in plan.stages:
        exclusions = {e.id: e.reason for e in stage.not_applicable}
        active = [a for a in stage.assertions if a.id not in exclusions]
        active_weights = sum(weights[c] for c in {a.criterion for a in active})
        facts: list[str] = []
        criteria: list[CriterionScore] = []
        failed = False
        for criterion in rubric.criteria:
            assertions = [a for a in active if a.criterion == criterion.id]
            if not assertions:
                continue
            maximum = Fraction(100 * criterion.weight, active_weights)
            share = maximum / len(assertions)
            reached = unknown = Fraction()
            ids: list[str] = []
            reasons: list[str] = []
            for expected in assertions:
                item = reported.get(expected.id)
                status = item.status if item else "not_measured"
                if item is None:
                    reasons.append("not_reported")
                elif status == "not_applicable":
                    status = "not_measured"
                    reasons.append("not_in_plan")
                if item and item.reason:
                    reasons.append(item.reason)
                if item and status == "passed":
                    receipt = receipts.get(item.evidence_id or "")
                    if receipt is None:
                        status = "not_measured"
                        reasons.append("evidence_missing")
                    elif run and (receipt.head, receipt.attempt, receipt.case_version) != (
                        run.head,
                        run.attempt,
                        run.case_version,
                    ):
                        facts.append("stale_head")
                        status = "not_measured"
                if status == "passed":
                    reached += share
                elif status == "not_measured":
                    unknown += share
                elif status == "failed" and expected.required:
                    failed = True
                if item and item.evidence_id and status in ("passed", "failed"):
                    ids.append(item.evidence_id)
            criteria.append(
                CriterionScore(
                    criterion=criterion.id,
                    maximum=maximum,
                    reached=reached,
                    upper=reached + unknown,
                    not_measured=unknown,
                    evidence_ids=tuple(ids),
                    reasons=tuple(reasons),
                )
            )
        lower = sum((c.reached for c in criteria), Fraction())
        upper = sum((c.upper for c in criteria), Fraction())
        verdict: Verdict = (
            "blocked" if facts else "failed" if failed else "incomplete" if lower != upper else "passed"
        )
        cards.append(
            StageCard(
                stage=stage.stage,
                criteria=tuple(criteria),
                lower=lower,
                upper=upper,
                blocking_facts=tuple(dict.fromkeys(facts)),
                verdict=verdict,
                evidence_ids=tuple(i for c in criteria for i in c.evidence_ids),
                reasons=tuple(exclusions.values()) + tuple(r for c in criteria for r in c.reasons),
            )
        )
    all_facts = tuple(
        dict.fromkeys(
            (*((run.blocking_facts) if run else ()), *(f for card in cards for f in card.blocking_facts))
        )
    )
    verdict = "blocked" if all_facts else max((c.verdict for c in cards), key=priority.__getitem__)
    return Scorecard(
        stages=tuple(cards),
        scored=sum(any(a.stage == c.stage for a in items) for c in cards),
        applicable=len(cards),
        lower=sum((c.lower for c in cards), Fraction()) / len(cards) if run else None,
        upper=sum((c.upper for c in cards), Fraction()) / len(cards) if run else None,
        verdict=verdict,
        blocking_facts=all_facts,
        tokens=run.tokens if run else None,
        checks_digest=run.checks_digest if run else None,
        case_set=run.case_set if run else None,
    )


class VersionComparison(Contract):
    token_difference: int | None
    left_verdict: str
    right_verdict: str
    exclusion_reasons: tuple[str, ...]
    better: bool


def compare_versions(left: Scorecard, right: Scorecard) -> VersionComparison:
    delta = right.tokens - left.tokens if right.tokens is not None and left.tokens is not None else None
    reasons: list[str] = []
    if delta is None:
        reasons.append("missing_usage")
    if left.case_set is None or left.case_set != right.case_set:
        reasons.append("different_case_set")
    if left.checks_digest is None or left.checks_digest != right.checks_digest:
        reasons.append("different_checks")
    for side, card in (("left", left), ("right", right)):
        if card.verdict != "passed":
            reasons.append(f"{side}:{card.verdict}")
    return VersionComparison(
        token_difference=delta,
        left_verdict=left.verdict,
        right_verdict=right.verdict,
        exclusion_reasons=tuple(reasons),
        better=not reasons and delta is not None and delta < 0,
    )
