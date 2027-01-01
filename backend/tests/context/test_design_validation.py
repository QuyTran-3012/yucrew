import json
from typing import Any

import pytest

from aegisflow.context.outputs import OutputFacts, OutputRejected, check_draft, complete_output, draft_schema
from aegisflow.contracts.artifacts import SystemDesign


def draft(**changes):
    data = dict(
        stack=[], components=[], connections=[], data=[], api=[], layout=[], decisions=[], assumptions=[]
    )
    data.update(changes)
    return data


def facts(**changes):
    values: dict[str, Any] = dict(
        design_scope="delta",
        designer="worker",
        design_library={"vue": {"vue": "3"}},
        current_stack={},
        commit_files=(),
    )
    values.update(changes)
    return OutputFacts(**values)


@pytest.mark.parametrize(
    ("data", "inputs", "code", "entry"),
    [
        (
            draft(
                stack=[
                    dict(id="s", name="vue", version="3.1", library_id="missing", in_library=True, reason="x")
                ]
            ),
            {},
            "design_unknown_library",
            "s",
        ),
        (
            draft(
                stack=[dict(id="s", name="vue", version="2", library_id="vue", in_library=True, reason="x")]
            ),
            {},
            "design_library_version",
            "s",
        ),
        (
            draft(
                stack=[
                    dict(id="s", name="vue", version="3.1", library_id="vue", in_library=False, reason="x")
                ]
            ),
            {},
            "design_library_misclassified",
            "s",
        ),
        (
            draft(
                stack=[dict(id="s", name="vue", version="3.1", library_id=None, in_library=False, reason="x")]
            ),
            {"design_library": {"frontend": {"vue": "3"}}},
            "design_library_misclassified",
            "s",
        ),
        (draft(), {"current_stack": {"vue": "3"}}, "design_removed_stack", "vue"),
        (draft(), {"design_scope": "full"}, "design_full_without_decision", "decisions"),
        (draft(), {}, "design_delta_no_change", "design"),
    ],
)
def test_context_rules_at_submission_and_completion(data, inputs, code, entry):
    context = facts(**inputs)
    for action in (
        lambda: check_draft("system_design", json.dumps(data), context),
        lambda: complete_output("system_design", data, context),
    ):
        with pytest.raises(OutputRejected) as error:
            action()
        assert (entry, code) in {(p.path, p.code) for p in error.value.problems}


@pytest.mark.parametrize(
    ("kind", "field", "value"),
    [
        ("system_design", "scope", "full"),
        ("system_design", "designer", "agent"),
        ("system_design", "design_digest", "0" * 64),
        ("system_design_review", "same_cli", True),
        ("system_design_review", "design_digest", "0" * 64),
    ],
)
def test_machine_fields_rejected_and_absent(kind, field, value):
    data = draft() if kind == "system_design" else {"findings": []}
    data[field] = value
    schema = draft_schema(kind)
    assert schema is not None and field not in schema["properties"]
    for action in (lambda: check_draft(kind, json.dumps(data)), lambda: complete_output(kind, data, facts())):
        with pytest.raises(OutputRejected) as error:
            action()
        assert any(p.path == field and p.code == "worker_field" for p in error.value.problems)


def test_worker_adds_machine_fields():
    data = draft(decisions=[dict(id="d", choice="x", alternatives="x", reason="x")])
    result = complete_output(
        "system_design", check_draft("system_design", json.dumps(data)), facts(design_scope="full")
    )
    model = SystemDesign.model_validate_json(result)
    assert model.scope == "full" and model.designer == "worker"


def test_delta_can_describe_a_new_component():
    data = draft(components=[dict(id="service", name="service", responsibility="new behavior")])
    context = facts()
    assert complete_output("system_design", check_draft("system_design", json.dumps(data), context), context)


def test_structural_refusal_names_entry_at_both_boundaries():
    data = draft(connections=[dict(id="link", source="missing", target="missing", description="x")])
    for action in (
        lambda: check_draft("system_design", json.dumps(data), facts()),
        lambda: complete_output("system_design", data, facts()),
    ):
        with pytest.raises(OutputRejected) as error:
            action()
        assert ("link", "design_unknown_component") in {(p.path, p.code) for p in error.value.problems}


@pytest.mark.parametrize(
    ("data", "code", "entry"),
    [
        (
            draft(
                components=[dict(id="same", name="x", responsibility="x")],
                assumptions=[dict(id="same", text="x")],
            ),
            "design_duplicate_id",
            "same",
        ),
        (
            draft(
                data=[
                    dict(
                        id="table",
                        name="x",
                        fields=[],
                        relations=[dict(id="relation", table="missing", description="x")],
                    )
                ]
            ),
            "design_unknown_table",
            "relation",
        ),
        (
            draft(
                api=[
                    dict(id="one", method="GET", path="/a/{id}", input="x", output="x", permission="x"),
                    dict(id="two", method="GET", path="/a/{x}", input="x", output="x", permission="x"),
                ]
            ),
            "design_duplicate_endpoint",
            "two",
        ),
        (
            draft(layout=[dict(id="protected", path=".env", responsibility="x")]),
            "design_protected_path",
            "protected",
        ),
        (
            draft(
                layout=[
                    dict(id="one", path="src", responsibility="x"),
                    dict(id="two", path="src", responsibility="x"),
                ]
            ),
            "design_duplicate_path",
            "two",
        ),
    ],
)
def test_structural_rules_rejected_at_both_boundaries(data, code, entry):
    for action in (
        lambda: check_draft("system_design", json.dumps(data), facts()),
        lambda: complete_output("system_design", data, facts()),
    ):
        with pytest.raises(OutputRejected) as error:
            action()
        assert (entry, code) in {(p.path, p.code) for p in error.value.problems}


def test_plan_digest_is_machine_owned():
    schema = draft_schema("plan")
    assert schema is not None and "design_digest" not in schema["properties"]
    with pytest.raises(OutputRejected) as error:
        check_draft("plan", json.dumps({"design_digest": "0" * 64}))
    assert any(p.path == "design_digest" and p.code == "worker_field" for p in error.value.problems)


def test_plan_schema_exposes_design_links_only_when_requested():
    legacy = draft_schema("plan")
    extended = draft_schema("plan", design=True)
    assert legacy is not None and extended is not None
    assert "uncovered" not in legacy["properties"]
    assert "design_refs" not in legacy["$defs"]["PlanTask"]["properties"]
    assert "uncovered" in extended["properties"]
    assert "design_refs" in extended["$defs"]["PlanTask"]["properties"]
