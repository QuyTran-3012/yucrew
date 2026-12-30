import random
from pathlib import Path

import pytest

from aegisflow.evaluation.benchmark import (
    Assertion,
    Evidence,
    PlannedAssertion,
    PlannedExclusion,
    Run,
    ScorePlan,
    StagePlan,
    compare_versions,
    load_rubric,
    score,
)

RUBRIC = Path("evals/rubrics/run-100/1.yaml")


def plan_of(*stages, exclusions=()):
    rubric = load_rubric(RUBRIC)
    return ScorePlan(
        stages=tuple(
            StagePlan(
                stage=stage,
                assertions=tuple(
                    PlannedAssertion(id=f"{stage}-{c.id}", criterion=c.id, required=True)
                    for c in rubric.criteria
                ),
                not_applicable=tuple(
                    PlannedExclusion(id=i, reason="excluded") for i in exclusions if i.startswith(f"{stage}-")
                ),
            )
            for stage in stages
        )
    )


def run_of(plan):
    items = tuple(
        Assertion(id=a.id, criterion=a.criterion, stage=s.stage, status="passed", evidence_id=a.id)
        for s in plan.stages
        for a in s.assertions
    )
    receipts = tuple(Evidence(id=a.id, head="h", attempt="a", case_version="1") for a in items)
    return Run(head="h", attempt="a", case_version="1", assertions=items), receipts


def test_stage_scores_missing_and_claimed_exclusion():
    rubric = load_rubric(RUBRIC)
    plan = plan_of("one", "two")
    run, evidence = run_of(plan)
    items = tuple(
        a.model_copy(update={"status": "not_applicable"}) if a.id == "one-correct_result" else a
        for a in run.assertions
        if a.stage == "one"
    )
    result = score(run.model_copy(update={"assertions": items}), rubric, evidence, plan)
    assert (result.scored, result.applicable) == (1, 2)
    assert (result.stages[0].lower, result.stages[0].upper) == (60, 100)
    assert "not_in_plan" in result.stages[0].reasons
    assert (result.stages[1].lower, result.stages[1].upper) == (0, 100)
    assert "not_reported" in result.stages[1].reasons
    assert (result.lower, result.upper, result.verdict) == (30, 100, "incomplete")


def test_excluded_criterion_rescales_and_invalid_plans():
    rubric = load_rubric(RUBRIC)
    plan = plan_of("one", exclusions=("one-correct_result",))
    run, evidence = run_of(plan)
    run = run.model_copy(
        update={"assertions": tuple(a for a in run.assertions if a.id != "one-correct_result")}
    )
    card = score(run, rubric, evidence, plan)
    assert (card.lower, card.upper, card.verdict) == (100, 100, "passed")
    with pytest.raises(ValueError):
        score(
            run,
            rubric,
            evidence,
            plan.model_copy(update={"stages": (plan.stages[0].model_copy(update={"assertions": ()}),)}),
        )
    all_excluded = plan_of("one", exclusions=tuple(a.id for a in plan.stages[0].assertions))
    with pytest.raises(ValueError):
        score(None, rubric, (), all_excluded)


def test_unknown_and_mismatched_assertions_rejected():
    rubric = load_rubric(RUBRIC)
    plan = plan_of("one")
    run, evidence = run_of(plan)
    for update in ({"id": "unknown"}, {"stage": "other"}, {"criterion": "other"}):
        bad = run.assertions[0].model_copy(update=update)
        with pytest.raises(ValueError):
            score(run.model_copy(update={"assertions": (bad,)}), rubric, evidence, plan)


def test_released_rubric_and_91_stale_per_stage():
    from hashlib import sha256

    assert (
        sha256(RUBRIC.read_bytes()).hexdigest()
        == "ba59f2e89712e51fbe5ca6f89ef6dc3514265785a219cca3a74a63d90b9e0581"
    )
    rubric = load_rubric(RUBRIC)
    base = plan_of("one", "two")
    stages = []
    for stage in base.stages:
        assertions = tuple(a for a in stage.assertions if a.criterion != "rerun_and_cost") + tuple(
            PlannedAssertion(id=f"{stage.stage}-cost-{i}", criterion="rerun_and_cost", required=True)
            for i in range(5)
        )
        stages.append(stage.model_copy(update={"assertions": assertions}))
    plan = ScorePlan(stages=tuple(stages))
    run, evidence = run_of(plan)
    items = tuple(
        a.model_copy(update={"status": "failed"}) if a.id.endswith("cost-0") else a for a in run.assertions
    )
    receipts = tuple(
        e.model_copy(update={"head": "old"}) if e.id in ("one-cost-1", "one-cost-2") else e for e in evidence
    )
    card = score(run.model_copy(update={"assertions": items}), rubric, receipts, plan)
    assert card.stages[0].lower == 91
    assert card.stages[0].verdict == "blocked"
    assert card.stages[1].verdict == "failed"
    assert card.verdict == "blocked"


def test_missing_run_and_version_comparison():
    rubric = load_rubric(RUBRIC)
    plan = plan_of("one")
    missing = score(None, rubric, (), plan)
    assert missing.lower is None and missing.upper is None
    assert (missing.scored, missing.applicable, missing.verdict) == (0, 1, "incomplete")
    assert (missing.stages[0].lower, missing.stages[0].upper) == (0, 100)
    old = Run(
        head="h", attempt="a", case_version="1", assertions=(), tokens=200, checks_digest="d", case_set="set"
    )
    new = old.model_copy(update={"tokens": 100, "blocking_facts": ("missing_required_check",)})
    comparison = compare_versions(score(old, rubric, (), plan), score(new, rubric, (), plan))
    assert comparison.token_difference == -100 and not comparison.better
    assert "right:blocked" in comparison.exclusion_reasons
    right = old.model_copy(update={"tokens": None, "case_set": "two", "checks_digest": "b"})
    left = new.model_copy(update={"tokens": None})
    result = compare_versions(score(left, rubric, (), plan), score(right, rubric, (), plan))
    assert not result.better
    assert {
        "missing_usage",
        "different_case_set",
        "different_checks",
        "left:blocked",
        "right:incomplete",
    } <= set(result.exclusion_reasons)


def test_failed_evidence_and_monotonic_random():
    rubric = load_rubric(RUBRIC)
    plan = plan_of("one", "two")
    run, evidence = run_of(plan)
    rng = random.Random(16)
    ranks = {"passed": 0, "incomplete": 1, "failed": 2, "blocked": 3}
    for _ in range(200):
        items = tuple(
            a.model_copy(update={"status": rng.choice(("passed", "failed", "not_measured"))})
            for a in run.assertions
        )
        passed = [i for i, a in enumerate(items) if a.status == "passed"]
        if not passed:
            continue
        i = rng.choice(passed)
        before = score(run.model_copy(update={"assertions": items}), rubric, evidence, plan)
        after_items = list(items)
        after_items[i] = items[i].model_copy(update={"status": rng.choice(("failed", "not_measured"))})
        after = score(run.model_copy(update={"assertions": tuple(after_items)}), rubric, evidence, plan)
        assert after.lower is not None and before.lower is not None
        assert after.upper is not None and before.upper is not None
        assert after.lower <= before.lower and after.upper <= before.upper
        assert ranks[after.verdict] >= ranks[before.verdict]
        if after_items[i].status == "failed":
            assert after_items[i].evidence_id in after.stages[i // 4].evidence_ids


def test_passed_without_receipt_is_not_measured():
    rubric = load_rubric(RUBRIC)
    plan = plan_of("one")
    run, evidence = run_of(plan)
    card = score(run, rubric, evidence[1:], plan)
    assert card.verdict == "incomplete" and card.upper == 100
    assert "evidence_missing" in card.stages[0].reasons


def test_rubric_rejects_changed_and_duplicate_yaml(tmp_path):
    path = tmp_path / "run-100" / "1.yaml"
    path.parent.mkdir()
    path.write_text("criteria: []")
    with pytest.raises(ValueError):
        load_rubric(path)
    path = tmp_path / "rubric.yaml"
    path.write_text("criteria: []\ncriteria:\n  - id: x\n    weight: 100\n    description: valid\n")
    with pytest.raises(ValueError):
        load_rubric(path)
