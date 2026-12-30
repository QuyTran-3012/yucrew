import json

from aegisflow.delivery.decision import read_export
from aegisflow.evaluation.cohort import Case, CaseOutcome, Cohort, CohortRun, Exclusion, pair_runs
from aegisflow.evaluation.office import summarize_office


def make_cohort(left=(100, 200, 300), right=(100, 200, 300), left_success=2, right_success=2):
    cases, outcomes, runs = [], [], []
    for i, (a, b) in enumerate(zip(left, right, strict=True)):
        case = Case(
            id=str(i),
            workflow="w",
            base="b",
            acceptance_digest="a",
            scope="s",
            environment="e",
            checks_digest="d",
        )
        cases.append(case)
        for system, tokens, successes in (("a", a, left_success), ("b", b, right_success)):
            outcomes.append(
                CaseOutcome(
                    case_id=case.id,
                    system=system,
                    outcome="succeeded" if i < successes else "failed",
                    first_pass=i == 0,
                    repair_rounds=i,
                    base="b",
                    acceptance_digest="a",
                    scope="s",
                    environment="e",
                    checks_digest="d",
                )
            )
            runs.append(
                CohortRun(
                    run_id=system + str(i),
                    case_id=case.id,
                    system=system,
                    kind="attempt",
                    tokens=tokens,
                    cached_tokens=0,
                    active_seconds=1,
                    waiting_seconds=2,
                )
            )
    return pair_runs(tuple(cases), tuple(outcomes), tuple(runs), ("a", "b"))


def export():
    records = [
        dict(kind="source", name="office", cached_in_input=True, checks_digest="d"),
        dict(kind="request", id="r", workflow="w", outcome="succeeded", first_pass=True, equivalence=None),
        dict(kind="request", id="r2", workflow="w", outcome="failed", first_pass=False, equivalence=None),
    ]

    def run(id, request_id, task_request_id, amount):
        return dict(
            kind="run",
            id=id,
            request_id=request_id,
            task_request_id=task_request_id,
            stage="s",
            status="done",
            input_tokens=amount,
            output_tokens=0,
            cached_tokens=0,
        )

    records += [run("one", "r", "r", 100), run("shared", None, None, 20), run("conflict", "r", "r2", 500)]
    return read_export("\n".join(json.dumps(x) for x in records).encode())


def test_stats_all_cost_and_unknown():
    result = summarize_office(export(), make_cohort())
    stats = result.overall.left
    assert (stats.planned, stats.compared, stats.succeeded, stats.tokens_per_success) == (3, 3, 2, 300)
    assert (stats.median_tokens_per_case, stats.p90_tokens_per_case, stats.total_tokens) == (200, 300, 600)
    assert (stats.median_active_seconds, stats.median_waiting_seconds) == (1, 2)
    assert result.overall.verdict == "inconclusive"
    unknown = summarize_office(export(), make_cohort(left=(100, None, 300)))
    assert unknown.overall.left.total_tokens is None
    assert unknown.overall.left.tokens_per_success is None
    assert unknown.overall.verdict == "inconclusive"


def test_worse_dominates_improved_success_and_history_is_separate():
    result = summarize_office(
        export(), make_cohort(left=(500, 500, 500), right=(100, 100, 100), left_success=3)
    )
    assert result.overall.verdict == "worse"
    assert "higher_tokens_per_success" in result.overall.reasons
    assert "stop_expansion" in result.overall.reasons
    assert result.workflows[0].verdict == "worse"
    assert result.shared.count == 1 and result.shared.tokens == 20
    assert result.conflicting_run_count == 1
    assert result.history[0].summary.known_tokens == 100
    assert any(reason.startswith("history:") for reason in result.overall.reasons)


def test_missing_side_and_zero_success_are_inconclusive():
    cohort = make_cohort(left_success=0)
    result = summarize_office(export(), cohort)
    assert result.overall.verdict == "inconclusive"
    assert "no_success" in result.overall.reasons
    pair = cohort.pairs[0]
    partial = cohort.model_copy(
        update={
            "pairs": cohort.pairs[1:],
            "excluded": (Exclusion(case=pair.case, reasons=("missing_left",)),),
        }
    )
    result = summarize_office(export(), partial)
    assert result.overall.verdict == "inconclusive"
    assert "fewer_pairs" in result.overall.reasons


def test_workflow_worse_cannot_be_hidden_by_better_overall():
    worse = make_cohort(left=(200,), right=(100,), left_success=1, right_success=1).pairs[0]
    better = make_cohort(left=(100,), right=(500,), left_success=1, right_success=1).pairs[0]
    better = better.model_copy(
        update={"case": better.case.model_copy(update={"id": "other", "workflow": "other"})}
    )
    cohort = Cohort(planned={"w": 1, "other": 1}, pairs=(worse, better), excluded=())
    result = summarize_office(export(), cohort)
    left, right = result.overall.left.tokens_per_success, result.overall.right.tokens_per_success
    assert left is not None and right is not None and left < right
    assert result.overall.verdict == "worse"
    assert "workflow_worse" in result.overall.reasons
