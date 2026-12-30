import pytest

from aegisflow.evaluation.cohort import Case, CaseOutcome, CohortRun, pair_runs, pair_sessions


def case():
    return Case(
        id="c", workflow="w", base="b", acceptance_digest="a", scope="s", environment="e", checks_digest="d"
    )


def outcome(system, **changes):
    return CaseOutcome(
        case_id="c",
        system=system,
        outcome="succeeded",
        first_pass=True,
        repair_rounds=0,
        base="b",
        acceptance_digest="a",
        scope="s",
        environment="e",
        checks_digest="d",
    ).model_copy(update=changes)


def run(system, run_id, tokens, **changes):
    return CohortRun(run_id=run_id, case_id="c", system=system, kind="attempt", tokens=tokens).model_copy(
        update=changes
    )


def test_all_runs_deduplicated_and_external_finished():
    a = run("a", "1", 500)
    b = run("a", "2", 100)
    c = run("b", "3", 50, model="different")
    result = pair_runs(
        (case(),), (outcome("a"), outcome("b", outcome="external_unverified")), (a, a, b, c), ("a", "b")
    )
    assert result.pairs[0].left.tokens == 600
    assert len(result.pairs[0].left.runs) == 2
    assert result.pairs[0].version_differences == ("model",)
    assert result.pairs[0].right.outcome.outcome == "external_unverified"
    assert pair_runs(
        (case(),), (outcome("a"), outcome("b")), (a, b.model_copy(update={"run_id": "1"})), ("a", "b")
    ).excluded[0].reasons == ("duplicate_run",)
    assert (
        pair_runs((case(),), (outcome("a"), outcome("b")), (a, run("a", "2", None)), ("a", "b"))
        .pairs[0]
        .left.tokens
        is None
    )


def test_exclusions_all_reasons_and_unknown_inputs():
    result = pair_runs(
        (case(),), (outcome("a", outcome="open", base="other", checks_digest="weak"),), (), ("a", "b")
    )
    assert result.excluded[0].reasons == (
        "left:not_finished",
        "left:base",
        "left:checks_digest",
        "missing_right",
    )
    with pytest.raises(ValueError):
        pair_runs((case(),), (outcome("unknown"),), (), ("a", "b"))
    with pytest.raises(ValueError):
        pair_runs((case(),), (), (run("a", "1", 1).model_copy(update={"case_id": "unknown"}),), ("a", "b"))


def test_sessions_require_known_matching_facts():
    pair = pair_runs(
        (case(),), (outcome("a"), outcome("b")), (run("a", "1", 1), run("b", "2", 1)), ("a", "b")
    ).pairs[0]
    session = {"failure": "f", "snapshot": "s", "cli": "c", "limits": "l"}
    assert pair_sessions(pair.left, pair.right, session, session) == (pair.left, pair.right)
    assert pair_sessions(pair.left, pair.right, session, {**session, "snapshot": None}) == ("snapshot",)
    other = pair.right.model_copy(update={"outcome": outcome("b", case_id="other")})
    assert pair_sessions(pair.left, other, session, session) == ("case",)


def test_partition_validation_and_all_comparability_facts():
    from pydantic import ValidationError

    from aegisflow.evaluation.cohort import Cohort

    result = pair_runs(
        (case(),),
        (
            outcome("a"),
            outcome(
                "b",
                base="other",
                acceptance_digest="other",
                scope="other",
                environment="other",
                checks_digest="other",
            ),
        ),
        (),
        ("a", "b"),
    )
    assert result.excluded[0].reasons == (
        "right:base",
        "right:acceptance_digest",
        "right:scope",
        "right:environment",
        "right:checks_digest",
    )
    with pytest.raises(ValidationError):
        Cohort(planned={"w": 2}, pairs=result.pairs, excluded=result.excluded)
