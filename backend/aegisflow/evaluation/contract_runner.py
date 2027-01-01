"""Chạy các kiểm tra hợp đồng trên fixture của ca."""

import json
from types import SimpleNamespace
from typing import Any

from aegisflow.api.decisions import approval_blockers_from_rows
from aegisflow.contracts.artifacts import (
    ARTIFACT_KINDS,
    DESIGN_ARTIFACT_KINDS,
    ArtifactError,
    Plan,
    SystemDesign,
    parse_artifact,
    validate_design_review,
    validate_plan,
    validate_verify,
)
from aegisflow.contracts.base import digest_of
from aegisflow.contracts.entities import GateKind
from aegisflow.delivery.git import GitFailed
from aegisflow.delivery.scope import TaskGrant, compare_trees
from aegisflow.evaluation.cases import CaseVersion, ContractResult, _read
from aegisflow.evaluation.contract_repo import fixture_trees
from aegisflow.orchestration.outputs import adapter_outputs, verdict
from aegisflow.orchestration.registry import Registry, RegistryError, RequestFlags
from aegisflow.quality.repro import prove_failure, repro_patch_problem
from aegisflow.quality.review import check_review
from aegisflow.quality.runner import SuiteReceipt


def _plan(value: Any, inputs: dict[str, Any]) -> None:
    if digest_of(value, {"digest"}) != value.digest:
        raise ArtifactError("digest_mismatch")
    validate_plan(value, inputs["acceptance"])


def _review(value: Any, inputs: dict[str, Any]) -> None:
    errors = check_review(value, inputs["plan"])
    if errors:
        raise ArtifactError(errors[0])


_RULES = {"plan": _plan, "review": _review}


def _gate(context: dict[str, Any]) -> ContractResult:
    gate = dict(context["gate"])
    gate["kind"] = GateKind(gate["kind"])
    latest = {kind: SimpleNamespace(**value) for kind, value in context["latest"].items()}
    blockers = approval_blockers_from_rows(
        SimpleNamespace(**context["request"]),  # type: ignore[arg-type]
        SimpleNamespace(**gate),  # type: ignore[arg-type]
        latest,
        context["plan_digest"],
        set(context["passed_checks"]),
        context["delivered"],
        tuple(context["disabled_reasons"]),
        context.get("open_threads", False),
    )
    if blockers:
        return ContractResult(
            outcome="rejected", code=blockers[0], place=gate["kind"].value, facts={"blockers": list(blockers)}
        )
    return ContractResult(outcome="accepted")


def _stage(case: CaseVersion, registry: Registry, prefix: str) -> ContractResult:
    item = case.case
    context = json.loads(_read(case.root, f"{prefix}/context.json"))
    assert item.stage is not None
    if registry.stages[item.stage].kind == "gate":
        return _gate(context)
    outputs = {f.rsplit(".", 1)[0]: f for f in item.fixtures if "/" not in f and f != "context.json"}
    if set(outputs) != adapter_outputs(registry.stages[item.stage], context["workflow"]):
        return ContractResult(outcome="rejected", code="artifact_invalid", place="outputs")
    values: dict[str, Any] = {}
    for kind, filename in sorted(outputs.items()):
        try:
            raw = _read(case.root, f"{prefix}/{filename}")
            if kind in ARTIFACT_KINDS or kind in DESIGN_ARTIFACT_KINDS:
                if kind == "system_design_review":
                    design = parse_artifact(
                        "system_design", _read(case.root, f"{prefix}/inputs/system_design.json")
                    )
                    draft = json.loads(raw)
                    draft["design_digest"] = digest_of(design)
                    draft["same_cli"] = False
                    raw = json.dumps(draft).encode()
                values[kind] = parse_artifact(kind, raw)
            elif not raw.strip():
                raise ArtifactError("invalid_artifact")
        except ArtifactError as error:
            return ContractResult(outcome="rejected", code=error.code, place=kind)
    for kind, rule in _RULES.items():
        if kind not in values:
            continue
        try:
            inputs = {
                f[7:-5]: parse_artifact(f[7:-5], _read(case.root, f"{prefix}/{f}"))
                for f in item.fixtures
                if f.startswith("inputs/") and f.endswith(".json")
            }
            rule(values[kind], inputs)
        except ArtifactError as error:
            return ContractResult(outcome="rejected", code=error.code, place=kind)
    if "system_design_review" in values:
        try:
            design = parse_artifact("system_design", _read(case.root, f"{prefix}/inputs/system_design.json"))
            validate_design_review(values["system_design_review"], SystemDesign.model_validate(design))
        except ArtifactError as error:
            return ContractResult(outcome="rejected", code=error.code, place="system_design_review")
    if "verify" in values:
        try:
            validate_verify(values["verify"], context.get("required_suites", ()))
        except ArtifactError as error:
            return ContractResult(outcome="rejected", code=error.code, place="verify")
    if "handoff" in values:
        handoff = values["handoff"]
        if handoff.task_key != context["task_key"]:
            return ContractResult(outcome="rejected", code="artifact_invalid", place="handoff")
        plan = parse_artifact("plan", _read(case.root, f"{prefix}/inputs/plan.json"))
        assert isinstance(plan, Plan)
        task = next(task for task in plan.tasks if task.key == context["task_key"])
        try:
            with fixture_trees(case, prefix, _read(case.root, f"{prefix}/{outputs['diff']}")) as (
                repo,
                base,
                tree,
            ):
                report = compare_trees(
                    repo, base, tree, (TaskGrant(key=task.key, allowed_files=task.allowed_files),)
                )
                if report.outside or report.forbidden:
                    return ContractResult(outcome="rejected", code="scope_violation", place="diff")
        except GitFailed as error:
            return ContractResult(outcome="rejected", code=error.code, place="diff")
    if "pr" in values:
        context["latest"]["pr"]["content"] = values["pr"].model_dump(mode="json")
        return _gate(context)
    if "repro" in values:
        try:
            with fixture_trees(case, prefix, _read(case.root, f"{prefix}/{outputs['patch']}")) as (
                repo,
                base,
                tree,
            ):
                problem = repro_patch_problem(repo, base, tree, test_file=values["repro"].file)
                if problem:
                    return ContractResult(outcome="rejected", code=problem, place="patch")
        except GitFailed as error:
            return ContractResult(outcome="rejected", code=error.code, place="patch")
        receipt = SuiteReceipt.model_validate_json(_read(case.root, f"{prefix}/inputs/receipt.json"))
        proof = prove_failure(receipt, suite=context["suite"], test_id=values["repro"].test_id)
        if not proof.accepted:
            return ContractResult(outcome="rejected", code=proof.reason, place="repro")
    error = verdict({kind: value.model_dump(mode="json") for kind, value in values.items()})
    if error is not None:
        return ContractResult(outcome="rejected", code=error.value, place="verdict")
    return ContractResult(outcome="accepted")


def run_contract_case(case: CaseVersion, registry: Registry) -> ContractResult:
    item = case.case
    prefix = f"evals/cases/{item.id}/{item.version}"
    if item.workflow is None:
        return _stage(case, registry, prefix)
    context = json.loads(_read(case.root, f"{prefix}/context.json"))
    flags = RequestFlags.model_validate(context["flags"])
    try:
        steps = registry.expand(item.workflow, flags, context["tasks"])
    except RegistryError as error:
        return ContractResult(outcome="rejected", code=error.code, place=error.path)
    return ContractResult(
        outcome="accepted", facts={"steps": [[step.stage_id, step.task_key] for step in steps]}
    )
