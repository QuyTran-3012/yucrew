import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from aegisflow.context.config import load_context_config
from aegisflow.context.outputs import OutputRejected, check_draft, complete_output
from aegisflow.context.source_tree import SourceTree
from aegisflow.contracts.artifacts import (
    Acceptance,
    Criterion,
    Framework,
    Handoff,
    IntakeFacts,
    Plan,
    Prototype,
    Repro,
    Stack,
    StackSignal,
    Tokens,
    digest_of,
    parse_artifact,
)
from aegisflow.execution.adapter import StageInput
from aegisflow.execution.output_facts import PRODUCERS, build_facts, plan_skills, selection_facts
from aegisflow.orchestration.registry import load_registry
from aegisflow.runtime.diff import WorkDiff


@pytest.fixture
def context():
    root = Path(__file__).resolve().parents[3]
    registry = load_registry(root)
    config = load_context_config(root, registry, {})
    config = config.model_copy(
        update={"skills": tuple(s.model_copy(update={"available": True}) for s in config.skills)}
    )
    stack = Stack(
        lang=(),
        framework=(Framework(name="react", version="1"),),
        ui=(),
        db=(),
        test=(),
        signals=(StackSignal(source="package.json", evidence="line 1: react"),),
    )
    stage_input = StageInput(
        project_id="p",
        request_id="r",
        request_key="REQ-1",
        title="Title",
        description=None,
        workflow="small-change",
        touches_ui=False,
        touches_backend=False,
        stage_id=next(iter(registry.stages)),
        task_key="TASK-1",
        run_id="r",
        attempt_id="a",
        generation=1,
        plan_version=1,
        base_sha="a" * 40,
        head_sha=None,
        snapshot_id="snap",
        artifacts={},
    )
    diff = WorkDiff(
        patch=b"patch", changed_files=("src/view.tsx",), file_sha256={"src/view.tsx": "b" * 64}, outside=()
    )
    return registry, config, stack, stage_input, diff


def draft(kind, data):
    return check_draft(kind, json.dumps(data))


def acceptance_draft(kind="manual"):
    check = {
        "manual": {"authorized_actor": "owner", "observation": "Review", "receipt_scope": "snapshot"},
        "test": {"suite": "unit", "test_id": "test-1"},
        "metric": {
            "unit": "ms",
            "comparator": "<",
            "threshold": 5,
            "measurement_scope": "task",
            "sample": "one",
            "environment": "test",
        },
    }[kind]
    return draft(
        "acceptance",
        {
            "criteria": [
                {
                    "id": "AC-1",
                    "text": "Check",
                    "how_to_check": kind,
                    "required": True,
                    "expected": "Pass",
                    "scope": "request",
                    kind: check,
                }
            ]
        },
    )


@pytest.mark.parametrize(
    ("scope", "intake", "expected"),
    [
        (
            "full",
            IntakeFacts(changes_data=False, changes_api=True, large=True, reason="API surface"),
            {"design_full": True, "design_large": True, "data_change": False, "api_change": True},
        ),
        (
            "delta",
            IntakeFacts(changes_data=True, changes_api=False, large=False, reason="Data model"),
            {"design_full": False, "design_large": False, "data_change": True, "api_change": False},
        ),
        (None, None, {}),
    ],
)
def test_selection_facts_use_stored_design_scope_and_intake(context, scope, intake, expected):
    _, _, _, stage_input, _ = context
    stage_input = stage_input.model_copy(update={"design_scope": scope, "intake_facts": intake})
    tree = cast(SourceTree, SimpleNamespace(paths=lambda: ()))

    facts = selection_facts(stage_input, tree, None)

    assert {key: facts[key] for key in expected} == expected
    if scope is None:
        assert "design_full" not in facts
        assert "design_large" not in facts
        assert "data_change" not in facts
        assert "api_change" not in facts


def facts(kind, data, ctx, acceptance=None, work_diff=None, cli="claude"):
    registry, config, stack, stage_input, _ = ctx
    return build_facts(
        kind,
        data,
        stage_input=stage_input,
        acceptance=acceptance,
        config=config,
        registry=registry,
        stack=stack,
        repo_skills=(),
        cli=cli,
        work_diff=work_diff,
    )


def test_producers_and_unsupported(context):
    for kind in PRODUCERS:
        item = acceptance_draft(kind)
        result = parse_artifact(
            "acceptance", complete_output("acceptance", item, facts("acceptance", item, context))
        )
        assert isinstance(result, Acceptance)
        assert isinstance(result.criteria[0], Criterion)
        assert result.criteria[0].producer == PRODUCERS[kind]
    item = acceptance_draft("metric")
    with pytest.raises(OutputRejected) as error:
        complete_output("acceptance", item, facts("acceptance", item, context))
    assert error.value.problems[0].code == "check_not_supported"


def test_plan_skills_and_digests(context):
    registry, config, stack, stage_input, _ = context
    tasks = [
        {
            "key": "TASK-1",
            "title": "Title",
            "goal": "Goal",
            "allowed_files": ["src/planner.ts"],
            "depends_on": [],
            "tests": [],
            "criteria": ["AC-1"],
            "touches_ui": False,
            "touches_backend": False,
            "risk": "low",
        },
        {
            "key": "TASK-2",
            "title": "Title",
            "goal": "Goal",
            "allowed_files": ["src/view.tsx"],
            "depends_on": [],
            "tests": [],
            "criteria": ["AC-1"],
            "touches_ui": False,
            "touches_backend": False,
            "risk": "low",
        },
    ]
    skills = plan_skills(
        tasks,
        config=config,
        registry=registry,
        stack=stack,
        repo_skills=(),
        request_tags=frozenset(),
        workflow=stage_input.workflow,
        cli="claude",
    )
    assert not any("react" in s.id for s in skills["TASK-1"])
    assert any("react" in s.id for s in skills["TASK-2"])
    assert all(
        s.sha256 == next(c.sha256 for c in config.skills if c.id == s.id)
        for group in skills.values()
        for s in group
    )
    acc_draft = acceptance_draft()
    acceptance = parse_artifact(
        "acceptance", complete_output("acceptance", acc_draft, facts("acceptance", acc_draft, context))
    )
    plan_draft = draft("plan", {"tasks": tasks, "required_suites": []})
    plan = parse_artifact(
        "plan", complete_output("plan", plan_draft, facts("plan", plan_draft, context, acceptance))
    )
    other = parse_artifact(
        "plan",
        complete_output("plan", plan_draft, facts("plan", plan_draft, context, acceptance, cli="codex")),
    )
    assert isinstance(plan, Plan)
    assert isinstance(other, Plan)
    assert plan.acceptance_digest == digest_of(acceptance)
    assert plan.digest == digest_of(plan, {"digest"})
    assert plan.digest != other.digest


@pytest.mark.parametrize(
    ("kind", "data"),
    [
        ("handoff", {"decisions": [], "open_questions": [], "tests_added": []}),
        (
            "repro",
            {
                "test_id": "test-1",
                "file": "src/view.tsx",
                "command": "test",
                "exit_code": 1,
                "failure_signature": "failure",
                "output_tail": "failed",
                "failed_before_fix": True,
            },
        ),
        (
            "prototype",
            {
                "mode": "static_html",
                "preview_urls": [],
                "states": [],
                "components": {"reused": [], "created": []},
                "preview_only_files": [],
                "changes": [{"path": "src/view.tsx", "task_key": "TASK-1"}],
            },
        ),
    ],
)
def test_work_diff_kinds(context, kind, data):
    item = draft(kind, data)
    with pytest.raises(ValueError):
        facts(kind, item, context)
    result = parse_artifact(
        kind, complete_output(kind, item, facts(kind, item, context, work_diff=context[4]))
    )
    if kind == "handoff":
        assert isinstance(result, Handoff)
        assert result.task_key == "TASK-1"
        assert result.changed_files == context[4].changed_files
    elif kind == "repro":
        assert isinstance(result, Repro)
        assert result.test_sha256 == context[4].file_sha256["src/view.tsx"]
    else:
        assert isinstance(result, Prototype)
        assert result.patch_sha256 == hashlib.sha256(context[4].patch).hexdigest()
        assert result.snapshot_id == context[3].snapshot_id


def test_tokens_round_trip(context):
    item = draft("tokens", {"used": {}, "proposed": []})
    result = parse_artifact("tokens", complete_output("tokens", item, facts("tokens", item, context)))
    assert isinstance(result, Tokens)
    assert result.digest == digest_of(result, {"digest"})


@pytest.mark.parametrize(
    ("kind", "data"),
    [
        ("review", {"verdict": "approve", "must_fix": [], "follow_up": []}),
        ("lessons", {"lessons": [], "proposals": []}),
    ],
)
def test_other_structured_kinds(context, kind, data):
    item = draft(kind, data)
    result = parse_artifact(kind, complete_output(kind, item, facts(kind, item, context)))
    assert result.model_dump(mode="json") == data


def test_plan_skills_filters_project_scope(context):
    registry, config, stack, stage_input, _ = context
    config = config.model_copy(
        update={
            "skills": tuple(
                skill.model_copy(update={"projects": ("other-project",)}) for skill in config.skills
            )
        }
    )
    tasks = [{"key": "TASK-1", "allowed_files": ["src/view.tsx"]}]
    result = plan_skills(
        tasks,
        config=config,
        registry=registry,
        stack=stack,
        repo_skills=(),
        request_tags=frozenset(),
        workflow=stage_input.workflow,
        cli="claude",
        project_id=stage_input.project_id,
    )
    assert result["TASK-1"] == ()
