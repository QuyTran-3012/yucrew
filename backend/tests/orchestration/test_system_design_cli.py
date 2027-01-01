import json
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from aegisflow.context.config import load_context_config
from aegisflow.context.outputs import OutputFacts, OutputRejected, check_draft
from aegisflow.context.source_tree import SourceTree
from aegisflow.contracts.artifacts import (
    Acceptance,
    Criterion,
    DesignDecision,
    IntakeFacts,
    ManualCheck,
    Stack,
    StackSignal,
    SystemDesign,
    digest_of,
)
from aegisflow.contracts.entities import Scope
from aegisflow.contracts.library import LibraryReleaseContent
from aegisflow.execution.adapter import StageInput
from aegisflow.execution.output_facts import build_facts
from aegisflow.orchestration.registry import load_registry

ROOT = Path(__file__).resolve().parents[3]


def _stage_input(registry):
    return StageInput(
        project_id="project-1",
        request_id="request-1",
        request_key="REQ-1",
        title="Add account settings",
        description=None,
        workflow="feature",
        design_choice="auto",
        design_scope="delta",
        intake_facts=IntakeFacts(
            changes_data=True, changes_api=False, large=False, reason="Adds a stored preference."
        ),
        touches_ui=False,
        touches_backend=False,
        stage_id="system_design",
        cli="codex",
        task_key=None,
        run_id="run-1",
        attempt_id="attempt-1",
        generation=1,
        plan_version=1,
        base_sha="a" * 40,
        head_sha=None,
        snapshot_id="snapshot-1",
        artifacts={},
    )


def test_system_design_facts_include_scope_designer_library_stack_and_base_files(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "src").mkdir()
    (root / "src" / "main.py").write_text("from fastapi import FastAPI\n", encoding="utf-8")
    (root / "pyproject.toml").write_text("[project]\nname='sample'\n", encoding="utf-8")
    import subprocess

    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "base",
        ],
        check=True,
    )
    sha = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
    tree = SourceTree(root, sha)
    registry = load_registry(ROOT)
    config = load_context_config(ROOT, registry, {})
    stage_input = _stage_input(registry)
    stack = Stack(
        lang=(),
        framework=(),
        ui=(),
        db=(),
        test=(),
        signals=(StackSignal(source="src/main.py", evidence="FastAPI"),),
    )
    library = cast(
        LibraryReleaseContent,
        SimpleNamespace(
            stacks=(
                SimpleNamespace(metadata=SimpleNamespace(supports={"FastAPI": "0.168"}, id="python-api")),
            )
        ),
    )

    facts = build_facts(
        "system_design",
        {},
        stage_input=stage_input,
        acceptance=None,
        config=config,
        registry=registry,
        stack=stack,
        repo_skills=(),
        cli="codex",
        tree=tree,
        library=library,
    )

    assert facts.design_scope == "delta"
    assert facts.designer == "codex"
    assert facts.design_library == {"python-api": {"FastAPI": "0.168"}}
    assert facts.current_stack == {}
    assert facts.commit_files == ("pyproject.toml", "src/main.py")


def test_plan_submit_requires_its_design_facts():
    with pytest.raises(OutputRejected) as error:
        check_draft("plan", json.dumps({"tasks": []}), facts=OutputFacts())
    assert any(item.code == "invalid_value" for item in error.value.problems)


def test_plan_submit_returns_first_missing_decision_link_then_accepts_repair():
    design = SystemDesign(
        scope="delta",
        designer="codex",
        stack=(),
        components=(),
        connections=(),
        data=(),
        api=(),
        layout=(),
        decisions=(
            DesignDecision(
                id="decision-1", choice="Use a boundary", alternatives="Inline", reason="Keep layers clear."
            ),
        ),
        assumptions=(),
    )
    acceptance = Acceptance(
        criteria=(
            Criterion(
                id="AC-1",
                text="The preference is saved.",
                how_to_check="manual",
                required=True,
                expected="Saved",
                producer="owner",
                scope=Scope.REQUEST,
                check_revision=1,
                evidence_source="owner",
                manual=ManualCheck(
                    authorized_actor="owner",
                    observation="Open settings",
                    receipt_scope="snapshot",
                ),
            ),
        )
    )
    facts = OutputFacts(
        base_sha="a" * 40,
        workflow="feature",
        config_digest="b" * 64,
        plan_version=1,
        acceptance=acceptance,
        task_skills={"TASK-1": ()},
        missing_skills=(),
        design=design,
        design_digest=digest_of(design),
    )
    task = {
        "key": "TASK-1",
        "title": "Implement the boundary",
        "goal": "Use the designed request boundary.",
        "allowed_files": ["src/main.py"],
        "depends_on": [],
        "tests": [],
        "criteria": ["AC-1"],
        "touches_ui": False,
        "touches_backend": True,
        "risk": "low",
        "design_refs": [],
    }
    draft = {"tasks": [task], "required_suites": []}

    with pytest.raises(OutputRejected) as error:
        check_draft("plan", json.dumps(draft), facts)
    assert error.value.problems[0].code == "plan_design_coverage"
    assert error.value.problems[0].path == "decision-1"

    repaired = {"tasks": [{**task, "design_refs": ["decision-1"]}], "required_suites": []}
    check_draft("plan", json.dumps(repaired), facts)
