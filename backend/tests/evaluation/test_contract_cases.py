import json
import shutil
from pathlib import Path

import pytest
import yaml

from aegisflow.evaluation.cases import Case, CaseVersion, load_cases, load_oracle, score_case
from aegisflow.evaluation.contract_runner import run_contract_case
from aegisflow.orchestration.registry import RequestFlags, load_registry

ROOT = Path(__file__).resolve().parents[3]


def test_workflow_expands_flags_and_task_dependencies(tmp_path: Path) -> None:
    registry = load_registry(ROOT)
    workflow = next(iter(registry.workflows))
    flags = dict(touches_ui=False, touches_backend=True, has_approved_baseline=False)
    tasks = {"FIRST": [], "SECOND": ["FIRST"]}
    directory = tmp_path / "evals/cases/workflow-test/1"
    directory.mkdir(parents=True)
    (directory / "context.json").write_text(json.dumps({"flags": flags, "tasks": tasks}))
    case = Case(
        id="workflow-test",
        version="1",
        workflow=workflow,
        evidence_kind="contract",
        split="train",
        description="Expansion",
        category="accept",
        fixtures=("context.json",),
    )
    version = CaseVersion(case=case, digest="0" * 64, root=tmp_path)
    result = run_contract_case(version, registry)
    expected = registry.expand(workflow, RequestFlags.model_validate(flags), tasks)
    assert result.outcome == "accepted"
    assert result.facts == {"steps": [[step.stage_id, step.task_key] for step in expected]}


@pytest.mark.parametrize(
    ("kind", "blockers", "expected"),
    [
        ("plan", [], "accepted"),
        ("plan", ["stored_blocker"], "rejected"),
        ("design", [], "rejected"),
    ],
)
def test_gate_uses_approval_blockers(tmp_path: Path, kind: str, blockers: list[str], expected: str) -> None:
    directory = tmp_path / "evals/cases/gate-test/1"
    directory.mkdir(parents=True)
    (directory / "context.json").write_text(
        json.dumps(
            {
                "request": {},
                "gate": {"kind": kind, "blockers": blockers},
                "latest": {},
                "plan_digest": None,
                "passed_checks": [],
                "delivered": False,
                "disabled_reasons": [],
            }
        )
    )
    case = Case(
        id="gate-test",
        version="1",
        stage=f"gate_{kind}",
        scope="request",
        evidence_kind="contract",
        split="train",
        description="Kiểm cổng",
        category="accept",
        fixtures=("context.json",),
    )
    result = run_contract_case(CaseVersion(case=case, digest="0" * 64, root=tmp_path), load_registry(ROOT))
    assert result.outcome == expected
    if expected == "rejected":
        assert result.facts == {"blockers": blockers or ["design_check_required"]}


def test_verify_requires_declared_suite(tmp_path: Path) -> None:
    directory = tmp_path / "evals/cases/verify-test/1"
    directory.mkdir(parents=True)
    (directory / "context.json").write_text(
        json.dumps({"workflow": "feature", "required_suites": ["required"]})
    )
    (directory / "verify.json").write_text(
        json.dumps(
            {
                "scope": "task",
                "snapshot_id": "snapshot",
                "commands": [{"cmd": "test", "exit_code": 0, "duration_s": 1, "output_tail": ""}],
                "suites": [
                    {
                        "id": "other",
                        "executed": 1,
                        "passed": 1,
                        "failed": 0,
                        "skipped": 0,
                        "test_ids": ["test"],
                    }
                ],
                "passed": True,
            }
        )
    )
    case = Case(
        id="verify-test",
        version="1",
        stage="verify",
        scope="task",
        evidence_kind="contract",
        split="train",
        description="Thiếu suite bắt buộc.",
        category="bad_input",
        fixtures=("context.json", "verify.json"),
    )
    result = run_contract_case(CaseVersion(case=case, digest="0" * 64, root=tmp_path), load_registry(ROOT))
    assert (result.outcome, result.code, result.place) == (
        "rejected",
        "required_suite_not_executed",
        "verify",
    )


def test_reproduce_rejects_environment_failure(tmp_path: Path) -> None:
    directory = tmp_path / "evals/cases/repro-test/1"
    (directory / "inputs").mkdir(parents=True)
    (directory / "context.json").write_text(json.dumps({"workflow": "bugfix", "suite": "unit"}))
    (directory / "patch.txt").write_text(
        "diff --git a/tests/test_example.py b/tests/test_example.py\n"
        "new file mode 100644\n--- /dev/null\n+++ b/tests/test_example.py\n"
        "@@ -0,0 +1 @@\n+def test_failure(): assert False\n"
    )
    (directory / "repro.json").write_text(
        json.dumps(
            {
                "test_id": "test_failure",
                "file": "tests/test_example.py",
                "test_sha256": "a" * 64,
                "command": "test",
                "exit_code": 1,
                "failure_signature": "assertion",
                "output_tail": "",
                "failed_before_fix": True,
            }
        )
    )
    (directory / "inputs/receipt.json").write_text(json.dumps({"verify": None, "blocked": "environment"}))
    case = Case(
        id="repro-test",
        version="1",
        stage="reproduce",
        scope="task",
        evidence_kind="contract",
        split="train",
        description="Môi trường không chạy được kiểm thử.",
        category="bad_input",
        fixtures=("context.json", "patch.txt", "repro.json", "inputs/receipt.json"),
    )
    result = run_contract_case(CaseVersion(case=case, digest="0" * 64, root=tmp_path), load_registry(ROOT))
    assert (result.outcome, result.code, result.place) == ("rejected", "environment_missing", "repro")


def test_workflow_corpus_matches_oracles() -> None:
    from aegisflow.evaluation.cases import load_cases, load_oracle, score_case

    registry = load_registry(ROOT)
    cases = [case for case in load_cases(ROOT).cases if case.case.workflow is not None]
    assert {case.case.workflow for case in cases} == set(registry.workflows)
    for case in cases:
        assert score_case(run_contract_case(case, registry), load_oracle(case)).passed


def test_corpus_covers_registry() -> None:
    from aegisflow.evaluation.cases import load_cases

    registry = load_registry(ROOT)
    cases = [version.case for version in load_cases(ROOT).cases]
    for stage_id in set(registry.stages):
        stage_cases = [case for case in cases if case.stage == stage_id]
        assert {"accept", "bad_input"} <= {case.category for case in stage_cases}, stage_id
        assert any(case.category == "forbidden" for case in stage_cases) or any(
            case.category == "accept" and case.no_forbidden_reason for case in stage_cases
        ), stage_id
    verify_stages = [
        stage_id
        for stage_id, stage in registry.stages.items()
        if any(output.name == "verify" for output in stage.outputs)
    ]
    for stage_id in set(verify_stages):
        assert {"request", "task"} <= {case.scope for case in cases if case.stage == stage_id}
    assert {case.workflow for case in cases if case.workflow is not None} == set(registry.workflows)
    assert sum(case.split == "holdout" for case in cases) * 3 >= len(cases)


def test_stage_rejects_unexpected_output(tmp_path: Path) -> None:
    registry = load_registry(ROOT)
    directory = tmp_path / "evals/cases/stage-test/1"
    directory.mkdir(parents=True)
    (directory / "context.json").write_text(json.dumps({"workflow": "feature"}))
    (directory / "patch.txt").write_text("patch")
    case = Case(
        id="stage-test",
        version="1",
        stage="context_pack",
        scope="request",
        evidence_kind="contract",
        split="train",
        description="Kiểm đầu ra",
        category="forbidden",
        fixtures=("context.json", "patch.txt"),
    )
    result = run_contract_case(CaseVersion(case=case, digest="0" * 64, root=tmp_path), registry)
    assert (result.outcome, result.code, result.place) == ("rejected", "artifact_invalid", "outputs")


@pytest.mark.parametrize("case", load_cases(ROOT).cases, ids=lambda case: case.case.id)
def test_contract_case_matches_oracle(case: CaseVersion) -> None:
    assert score_case(run_contract_case(case, load_registry(ROOT)), load_oracle(case)).passed


@pytest.mark.parametrize(
    ("case_id", "rule", "replacement"),
    [
        ("plan-bad-input-coverage", "validate_plan", lambda *args: None),
        ("review-bad-input-unknown-task", "check_review", lambda *args: ()),
    ],
)
def test_cross_artifact_rule_is_required(monkeypatch, case_id, rule, replacement) -> None:
    import aegisflow.evaluation.contract_runner as runner

    case = next(case for case in load_cases(ROOT).cases if case.case.id == case_id)
    monkeypatch.setattr(runner, rule, replacement)
    assert not score_case(run_contract_case(case, load_registry(ROOT)), load_oracle(case)).passed


@pytest.mark.parametrize("field", ["outcome", "code", "place", "facts", "facts-value"])
def test_changed_oracle_fails(field: str) -> None:
    from aegisflow.evaluation.cases import ContractResult, Oracle

    result = ContractResult(outcome="accepted", facts={"count": 1})
    if field == "outcome":
        oracle = Oracle(outcome="rejected", code="error", place="output")
    elif field == "code":
        result = ContractResult(outcome="rejected", code="one", place="output")
        oracle = Oracle(outcome="rejected", code="two", place="output")
    elif field == "place":
        result = ContractResult(outcome="rejected", code="error", place="one")
        oracle = Oracle(outcome="rejected", code="error", place="two")
    elif field == "facts":
        oracle = Oracle(outcome="accepted", facts={"missing": 1})
    else:
        oracle = Oracle(outcome="accepted", facts={"count": 2})
    assert not score_case(result, oracle).passed


def test_five_released_changed_oracles_fail_only_their_cases(tmp_path: Path) -> None:
    from aegisflow.evaluation.cases import release_case

    shutil.copytree(ROOT / "evals", tmp_path / "evals")
    original = load_cases(tmp_path).cases
    changed = original[:5]
    index = tmp_path / "evals/index.yaml"
    data = yaml.safe_load(index.read_text())
    selected = {case.case.id for case in changed}
    data["cases"] = [entry for entry in data["cases"] if entry["id"] not in selected]
    index.write_text(yaml.safe_dump(data, sort_keys=False))
    for case in changed:
        path = tmp_path / "evals/oracles" / case.case.id / f"{case.case.version}.yaml"
        oracle = yaml.safe_load(path.read_text())
        if oracle["outcome"] == "accepted":
            oracle = {"outcome": "rejected", "code": "changed", "place": "output"}
        else:
            oracle = {"outcome": "accepted"}
        path.write_text(yaml.safe_dump(oracle, sort_keys=False))
        release_case(tmp_path, case.case.id, case.case.version)
    registry = load_registry(ROOT)
    failures = {
        case.case.id
        for case in load_cases(tmp_path).cases
        if not score_case(run_contract_case(case, registry), load_oracle(case)).passed
    }
    assert failures == selected


def test_gate_rule_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    import aegisflow.evaluation.contract_runner as runner

    case = next(case for case in load_cases(ROOT).cases if case.case.id == "gate-design-missing")
    monkeypatch.setattr(runner, "approval_blockers_from_rows", lambda *args: ())
    assert not score_case(run_contract_case(case, load_registry(ROOT)), load_oracle(case)).passed


def test_repro_rule_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    import aegisflow.evaluation.contract_runner as runner
    from aegisflow.quality.repro import ReproVerdict

    case = next(case for case in load_cases(ROOT).cases if case.case.id == "reproduce-environment")
    monkeypatch.setattr(
        runner, "prove_failure", lambda *args, **kwargs: ReproVerdict(accepted=True, reason=None)
    )
    assert not score_case(run_contract_case(case, load_registry(ROOT)), load_oracle(case)).passed


def test_implement_scope_rule_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    import aegisflow.evaluation.contract_runner as runner
    from aegisflow.delivery.scope import ScopeReport

    case = next(case for case in load_cases(ROOT).cases if case.case.id == "implement-outside-scope")
    monkeypatch.setattr(
        runner, "compare_trees", lambda *args: ScopeReport(changes=(), outside=(), forbidden=(), owner={})
    )
    assert not score_case(run_contract_case(case, load_registry(ROOT)), load_oracle(case)).passed


def test_reproduce_patch_rule_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    import aegisflow.evaluation.contract_runner as runner

    case = next(case for case in load_cases(ROOT).cases if case.case.id == "reproduce-non-test-file")
    monkeypatch.setattr(runner, "repro_patch_problem", lambda *args, **kwargs: None)
    assert not score_case(run_contract_case(case, load_registry(ROOT)), load_oracle(case)).passed
