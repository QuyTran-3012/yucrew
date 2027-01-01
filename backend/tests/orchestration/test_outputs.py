from pathlib import Path

import pytest

from aegisflow.orchestration.outputs import accepted_outputs, adapter_outputs, available_inputs
from aegisflow.orchestration.registry import RequestFlags, load_registry

REGISTRY = load_registry(Path(__file__).resolve().parents[3])


def test_evidence_is_sealed_with_the_review_and_never_written_by_an_adapter():
    for stage in REGISTRY.stages.values():
        written = adapter_outputs(stage, "feature")
        assert not written & {"evidence", "checkpoint", "approval", "merge_receipt"}
        extra = accepted_outputs(stage, "feature") - written
        assert extra == ({"evidence"} if "review" in written else set())


@pytest.mark.parametrize("workflow", sorted(REGISTRY.workflows))
@pytest.mark.parametrize("touches_ui", [False, True])
@pytest.mark.parametrize("has_baseline", [False, True])
def test_every_step_up_to_the_pr_gate_finds_its_inputs(workflow, touches_ui, has_baseline):
    if workflow == "ui-feature" and not touches_ui:
        pytest.skip("ui-feature needs a UI task")
    flags = RequestFlags(
        touches_ui=touches_ui, touches_backend=not touches_ui, has_approved_baseline=has_baseline
    )
    steps = REGISTRY.expand(workflow, flags, {"TASK-1": ()})
    final = len(steps) - len(REGISTRY.workflows[workflow].final.stages)
    kinds: set[str] = set()
    design_approved = False
    for index, step in enumerate(steps):
        stage = REGISTRY.stages[step.stage_id]
        if step.skipped:
            continue
        available = available_inputs(
            REGISTRY, workflow, flags, kinds, in_final=index >= final, design_approved=design_approved
        )
        missing = [name for name in stage.inputs if name.split(".")[0] not in available]
        assert not missing, (step.stage_id, missing)
        if stage.kind == "gate":
            if index >= final:
                break
            design_approved = design_approved or step.stage_id in REGISTRY.workflows[workflow].design.stages
        kinds |= accepted_outputs(stage, workflow)


def test_candidate_needs_accepted_task_outputs():
    flags = RequestFlags(touches_ui=False, touches_backend=True, has_approved_baseline=False)
    early = available_inputs(REGISTRY, "feature", flags, {"diff"}, in_final=True, design_approved=False)
    assert "candidate" not in early


@pytest.mark.parametrize(
    ("kind", "content", "expected"),
    [
        ("verify", {"passed": False}, "test_fail"),
        ("design_check", {"passed": False}, "design_check_fail"),
        ("browser_qa", {"passed": False}, "qa_fail"),
        ("review", {"verdict": "changes", "must_fix": []}, "review_changes"),
        ("review", {"verdict": "approve", "must_fix": [{"task_key": "TASK-1"}]}, "review_changes"),
        (
            "security",
            {"passed": True, "findings": [{"severity": "high", "status": "open"}]},
            "security_blocked",
        ),
        ("security", {"passed": False, "findings": []}, "security_blocked"),
        ("verify", {"passed": True}, None),
    ],
)
def test_report_verdict(kind, content, expected):
    from aegisflow.orchestration.outputs import verdict

    assert verdict({kind: content}) == expected


def test_intake_facts_are_required_only_for_new_design_workflows():
    from tests.orchestration.conftest import REGISTRY

    stage = REGISTRY.stages["intake"]
    for workflow in ("feature", "ui-feature", "refactor"):
        assert "intake_facts" in adapter_outputs(stage, workflow, "auto")
        assert "intake_facts" not in adapter_outputs(stage, workflow, None)
    for workflow in ("bugfix", "small-change", "scaffold"):
        assert "intake_facts" not in adapter_outputs(stage, workflow, "auto")


def test_intake_instruction_is_only_added_when_facts_are_required():
    from aegisflow.execution.stage_context import _intake_facts_instruction

    assert _intake_facts_instruction(frozenset({"requirements", "acceptance"})) == ""
    instruction = _intake_facts_instruction(frozenset({"intake_facts"}))
    for term in ("changes_data", "changes_api", "large", "text change on a page", "reason"):
        assert term in instruction
