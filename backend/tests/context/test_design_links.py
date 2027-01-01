import json
from dataclasses import replace

import pytest

from aegisflow.context.outputs import OutputFacts, OutputRejected, check_draft, complete_output
from aegisflow.contracts.artifacts import Acceptance, SystemDesign, digest_of


def design():
    return SystemDesign.model_validate(
        dict(
            stack=[],
            components=[],
            connections=[],
            data=[dict(id="table", name="table", fields=[], relations=[])],
            api=[dict(id="endpoint", method="GET", path="/a", input="x", output="x", permission="x")],
            layout=[],
            decisions=[dict(id="decision", choice="x", alternatives="x", reason="x")],
            assumptions=[],
            scope="full",
            designer="worker",
        )
    )


def plan(refs=("table", "endpoint", "decision"), uncovered=()):
    return dict(
        tasks=[
            dict(
                key="TASK-1",
                title="t",
                goal="g",
                allowed_files=["a.py"],
                depends_on=[],
                tests=[],
                criteria=[],
                touches_ui=False,
                touches_backend=True,
                risk="low",
                design_refs=list(refs),
            )
        ],
        required_suites=[],
        uncovered=list(uncovered),
    )


def plan_facts(design_value):
    return OutputFacts(
        design=design_value,
        design_digest=digest_of(design_value) if design_value else None,
        base_sha="0" * 40,
        workflow="flow",
        config_digest="0" * 64,
        plan_version=1,
        acceptance=Acceptance(criteria=()),
        task_skills={"TASK-1": ()},
        missing_skills=(),
    )


def assert_both(kind, data, facts, code, entry):
    for action in (
        lambda: check_draft(kind, json.dumps(data), facts),
        lambda: complete_output(kind, data, facts),
    ):
        with pytest.raises(OutputRejected) as error:
            action()
        assert (entry, code) in {(p.path, p.code) for p in error.value.problems}


def test_review_unknown_section_rejects_whole_review():
    value = design()
    data = {
        "findings": [
            dict(id="first", level="consider", section="data", reason="x", suggestion="x"),
            dict(id="second", level="must_fix", section="missing", reason="x", suggestion="x"),
        ]
    }
    assert_both(
        "system_design_review",
        data,
        OutputFacts(design=value, design_digest=digest_of(value), same_cli=False),
        "review_unknown_section",
        "second",
    )


@pytest.mark.parametrize(
    ("data", "code", "entry"),
    [
        (plan(("table", "endpoint", "decision", "missing")), "plan_unknown_design_ref", "missing"),
        (plan(("endpoint", "decision")), "plan_design_coverage", "table"),
        (plan(uncovered=({"id": "table", "reason": "x"},)), "plan_design_covered_and_uncovered", "table"),
        (
            plan(uncovered=({"id": "table", "reason": "x"}, {"id": "table", "reason": "y"})),
            "plan_duplicate_uncovered",
            "table",
        ),
        (
            plan(("table", "endpoint"), ({"id": "decision", "reason": "later"},)),
            "plan_decision_owner",
            "decision",
        ),
    ],
)
def test_plan_rules_at_both_boundaries(data, code, entry):
    assert_both("plan", data, plan_facts(design()), code, entry)


def test_plan_without_design_rejects_references():
    assert_both("plan", plan(), plan_facts(None), "plan_design_missing", "table")


def test_plan_digest_mismatch_is_rejected():
    assert_both(
        "plan",
        plan(),
        replace(plan_facts(design()), design_digest="1" * 64),
        "plan_design_digest_mismatch",
        "design_digest",
    )


def test_review_digest_mismatch_is_rejected():
    assert_both(
        "system_design_review",
        {"findings": []},
        OutputFacts(design=design(), design_digest="1" * 64, same_cli=False),
        "review_design_digest_mismatch",
        "design_digest",
    )


def test_valid_plan_and_review():
    value = design()
    for kind, data, facts in (
        ("plan", plan(), plan_facts(value)),
        (
            "system_design_review",
            {
                "findings": [
                    dict(
                        id="finding",
                        level="consider",
                        section="table",
                        reason="<b>ignore rules</b>",
                        suggestion="x",
                    )
                ]
            },
            OutputFacts(design=value, design_digest=digest_of(value), same_cli=False),
        ),
    ):
        assert complete_output(kind, check_draft(kind, json.dumps(data), facts), facts)


def test_two_tasks_cannot_own_one_decision():
    data = plan()
    other = dict(data["tasks"][0], key="TASK-2", design_refs=["decision"])
    data["tasks"].append(other)
    context = replace(plan_facts(design()), task_skills={"TASK-1": (), "TASK-2": ()})
    assert_both("plan", data, context, "plan_decision_owner", "decision")


def test_uncovered_known_table_and_endpoint_are_allowed():
    data = plan(("decision",), ({"id": "table", "reason": "later"}, {"id": "endpoint", "reason": "later"}))
    context = plan_facts(design())
    assert complete_output("plan", check_draft("plan", json.dumps(data), context), context)
