"""Validated, immutable workflow contracts; no execution or service integration."""

import hashlib
from collections.abc import Hashable, Mapping, Sequence
from itertools import product
from pathlib import Path
from typing import Annotated, Any, Literal, Self

import yaml
from pydantic import Field, ValidationError, model_serializer, model_validator
from yaml.events import AliasEvent
from yaml.nodes import MappingNode, Node

from aegisflow.contracts.artifacts import DesignScope, IntakeFacts
from aegisflow.contracts.base import Contract, Flag, FrozenMap, Id, Revision, Sha256, canonical_json
from aegisflow.contracts.entities import Scope
from aegisflow.orchestration.route_rules import RouteRules, load_rules

type Condition = Literal[
    "request.touches_ui",
    "request.touches_backend",
    "request.needs_design",
    "request.needs_system_design",
    "request.needs_design_review",
]
type DesignChoice = Literal["auto", "always", "skip"]


def has_system_design(registry: "Registry", workflow: str, choice: DesignChoice | None) -> bool:
    """Whether this pinned workflow has the conditional system design step."""
    if choice is None:
        return False
    definition = registry.workflows.get(workflow)
    return bool(
        definition
        and any(
            definition.planning_when.get(stage_id) == "request.needs_system_design"
            for stage_id in definition.planning
        )
    )


def decide_scope(facts: IntakeFacts, *, choice: DesignChoice, has_code: bool) -> DesignScope:
    if not has_code:
        return "full"
    if choice == "skip":
        return "none"
    if choice == "always" or facts.changes_data or facts.changes_api or facts.large:
        return "delta"
    return "none"


type WriteMode = Literal["read_only", "isolated_copy", "worker_git"]
# Output model viết ở mọi workflow; chỉ workflow `generated` mới để worker dựng từ template.
_AUTHORED = frozenset({"plan", "plan_md", "requirements", "acceptance", "diff", "handoff"})
type Minutes = Annotated[float, Field(strict=True, gt=0, allow_inf_nan=False)]


class RegistryError(ValueError):
    def __init__(self, code: str, path: str):
        self.code = code
        self.path = path
        super().__init__(f"{code}: {path}")


class _YamlError(ValueError):
    pass


class _Loader(yaml.SafeLoader):
    def compose_node(self, parent: Node | None, index: Any) -> Node | None:
        event = self.peek_event()
        if isinstance(event, AliasEvent) or getattr(event, "anchor", None) is not None:
            raise _YamlError("yaml_reference")
        return super().compose_node(parent, index)

    def construct_mapping(self, node: MappingNode, deep: bool = False) -> dict[Hashable, Any]:
        result: dict[Hashable, Any] = {}
        for key_node, value_node in node.value:
            if key_node.value == "<<":
                raise _YamlError("yaml_reference")
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str):
                raise _YamlError("invalid_contract")
            if key in result:
                raise _YamlError("duplicate_key")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


class RequestFlags(Contract):
    touches_ui: Flag
    touches_backend: Flag
    has_approved_baseline: Flag
    design_choice: DesignChoice | None = None
    design: DesignScope | None = None
    design_large: Flag | None = None

    @model_serializer(mode="wrap")
    def omit_unknown_design_size(self, handler):
        values = handler(self)
        if self.design_large is None:
            values.pop("design_large", None)
        return values


class Budget(Contract):
    max_tokens: Revision | None = None
    max_minutes: Minutes


class Cli(Contract):
    default: Id


class OutputDef(Contract):
    name: Id
    classification: Literal["structured", "blob", "system_ref"] = Field(alias="class")
    owner: Literal["llm", "worker", "api"]

    @model_validator(mode="after")
    def validate_owner(self) -> Self:
        owners = {"approval": "api", "checkpoint": "worker", "merge_receipt": "worker"}
        if self.classification == "system_ref":
            if owners.get(self.name) != self.owner:
                raise ValueError("invalid system reference owner")
        elif self.name in owners or self.owner == "api":
            raise ValueError("system record requires a system reference")
        return self

    # Accept both the public field name from model_dump and the YAML alias.
    model_config = {"validate_by_name": True}


class ConditionalOutputs(Contract):
    workflow: Id
    outputs: tuple[OutputDef, ...]


class FailureRoute(Contract):
    route: Id
    max_rounds: Annotated[Revision, Field(le=2)]


class StageDef(Contract):
    label: Id
    kind: Literal["llm", "deterministic", "gate"]
    scope: Scope
    role: Id
    cli: Cli | None = None
    model_tier: Literal["cheap", "strong"] | None = None
    inputs: tuple[Id, ...]
    optional_inputs: tuple[Id, ...] = ()
    outputs: tuple[OutputDef, ...]
    conditional_outputs: tuple[ConditionalOutputs, ...] = ()
    write_mode: WriteMode
    budget: Budget | None = None
    resume_session_on_fix: Flag = False
    on_fail: FailureRoute | None = None
    scope_error: FailureRoute | None = None

    @property
    def all_outputs(self) -> tuple[OutputDef, ...]:
        return self.outputs + tuple(output for group in self.conditional_outputs for output in group.outputs)

    @model_validator(mode="after")
    def validate_stage(self) -> Self:
        if self.kind == "llm":
            if self.cli is None or self.model_tier is None or self.write_mode == "worker_git":
                raise ValueError("invalid LLM execution contract")
            if any(output.classification == "system_ref" for output in self.all_outputs):
                raise ValueError("LLM cannot produce system records")
        elif self.cli is not None or self.model_tier is not None or self.resume_session_on_fix:
            raise ValueError("model settings require an LLM stage")
        if not self.outputs:
            raise ValueError("stage must declare outputs")
        for group in (self.outputs, *(self.outputs + item.outputs for item in self.conditional_outputs)):
            if len({output.name for output in group}) != len(group):
                raise ValueError("output has multiple declarations")
        if len({group.workflow for group in self.conditional_outputs}) != len(self.conditional_outputs):
            raise ValueError("duplicate conditional workflow")
        return self


class DesignGroup(Contract):
    when: Condition
    stages: tuple[Id, ...]


class FinalGroup(Contract):
    prepare: Literal["clean_candidate"]
    stages: tuple[Id, ...]
    when: FrozenMap[Id, Condition] = Field(default_factory=dict, validate_default=True)


class RequestSource(Contract):
    name: Id
    origin: Literal["request", "repo_base", "config", "approved_baseline"]
    when: Condition | None = None


class WorkflowDef(Contract):
    name: Id
    planning: tuple[Id, ...]
    planning_when: FrozenMap[Id, Condition] = Field(default_factory=dict, validate_default=True)
    after_plan: tuple[Id, ...] = ()
    design: DesignGroup
    per_task: tuple[Id, ...]
    final: FinalGroup
    request_sources: tuple[RequestSource, ...]
    baseline_from_base: Flag = False
    # Worker dựng plan và mã từ template: chạy lại ra đúng kết quả cũ, nên lỗi chặn ngay thay vì sửa,
    # và route tạo request thường không nhận workflow này.
    generated: Flag = False
    max_extra_attempts_per_request: Revision
    budget: Budget | None = None


class StageRunKey(Contract):
    stage_id: Id
    scope: Scope
    task_id: Id | None = None
    revision: Revision
    run_no: Revision

    def __hash__(self) -> int:
        return hash((self.stage_id, self.scope, self.task_id, self.revision, self.run_no))

    @model_validator(mode="after")
    def validate_scope(self) -> Self:
        if (self.scope == Scope.TASK) != (self.task_id is not None):
            raise ValueError("task_id required exactly for task scope")
        return self


class ResolvedStage(Contract):
    stage_id: Id
    scope: Scope
    skipped: Flag
    reason: Id | None = None

    @model_validator(mode="after")
    def validate_reason(self) -> Self:
        if self.skipped != (self.reason is not None):
            raise ValueError("skip reason required exactly for skipped stages")
        return self


class Step(ResolvedStage):
    """Một bước của request: stage đã giải, kèm task nếu bước thuộc một task."""

    task_key: Id | None = None


class Registry(Contract):
    stages: FrozenMap[Id, StageDef]
    workflows: FrozenMap[Id, WorkflowDef]
    digest: Sha256
    route_rules: RouteRules | None = None

    def needs_design(self, workflow: str, flags: RequestFlags) -> bool:
        self._workflow(workflow)
        return flags.touches_ui and workflow != "refactor" and not flags.has_approved_baseline

    def _workflow(self, workflow: str) -> WorkflowDef:
        if workflow not in self.workflows:
            raise RegistryError("unknown_workflow", "workflows")
        return self.workflows[workflow]

    def condition(self, when: Condition, workflow: str, flags: RequestFlags) -> bool | None:
        conditions = {
            "request.touches_ui": flags.touches_ui,
            "request.touches_backend": flags.touches_backend,
            "request.needs_design": self.needs_design(workflow, flags),
            "request.needs_system_design": None if flags.design is None else flags.design != "none",
            "request.needs_design_review": (
                None
                if flags.design is None
                else flags.design == "full" or (flags.design == "delta" and flags.design_large is True)
            ),
        }
        return conditions[when]

    def resolve(self, workflow: str, flags: RequestFlags) -> tuple[ResolvedStage, ...]:
        definition = self._workflow(workflow)
        path = f"workflows/{workflow}.yaml"
        if workflow == "ui-feature" and not flags.touches_ui:
            raise RegistryError("missing_ui_task", path)
        result: list[ResolvedStage] = []
        groups: tuple[tuple[tuple[str, ...], Condition | None, Scope | None], ...] = (
            (definition.planning, None, None),
            (definition.after_plan, None, None),
            (definition.design.stages, definition.design.when, None),
            (definition.per_task, None, Scope.TASK),
            (definition.final.stages, None, Scope.REQUEST),
        )
        for group_index, (stage_ids, group_condition, scope) in enumerate(groups):
            for stage_id in stage_ids:
                if scope is not None and scope != self.stages[stage_id].scope and stage_id != "verify":
                    raise RegistryError("invalid_scope", path)
                condition = group_condition
                if group_index == 0:
                    condition = definition.planning_when.get(stage_id)
                if group_index == len(groups) - 1:
                    condition = definition.final.when.get(stage_id)
                if (
                    condition in ("request.needs_system_design", "request.needs_design_review")
                    and flags.design_choice is None
                ):
                    continue
                skipped = condition is not None and self.condition(condition, workflow, flags) is False
                reason = None
                if skipped:
                    reason = f"condition false: {condition}"
                    if group_condition and workflow == "refactor":
                        reason = "refactor keeps the approved look"
                    elif group_condition and flags.has_approved_baseline:
                        reason = "approved baseline replaces design"
                result.append(
                    ResolvedStage(
                        stage_id=stage_id,
                        scope=scope or self.stages[stage_id].scope,
                        skipped=skipped,
                        reason=reason,
                    )
                )
        return tuple(result)

    def expand(
        self, workflow: str, flags: RequestFlags, tasks: Mapping[str, Sequence[str]]
    ) -> tuple[Step, ...]:
        """Bước của một request theo task, giống resolveStages trong web/src/lib/registry.ts.

        `tasks` là {key: depends_on} theo thứ tự trong plan; task được xếp theo phụ thuộc.
        request.cursor là chỉ số trong kết quả này.
        """
        definition = self._workflow(workflow)
        pending = dict(tasks)
        keys: list[str] = []
        while pending:
            ready = next((k for k, needs in pending.items() if all(n in keys for n in needs)), None)
            if ready is None:
                raise RegistryError("invalid_task_dependencies", f"workflows/{workflow}.yaml")
            keys.append(ready)
            del pending[ready]

        resolved = iter(self.resolve(workflow, flags))

        def take(count: int) -> list[ResolvedStage]:
            return [next(resolved) for _ in range(count)]

        def step(stage: ResolvedStage, key: str | None = None, scope: Scope | None = None) -> Step:
            return Step(**stage.model_dump() | {"task_key": key, "scope": scope or stage.scope})

        planning_count = sum(
            definition.planning_when.get(stage_id)
            not in ("request.needs_system_design", "request.needs_design_review")
            or flags.design_choice is not None
            for stage_id in definition.planning
        )
        steps = [step(stage) for stage in take(planning_count)]
        for stage in take(len(definition.after_plan)):
            if stage.scope == Scope.TASK:
                steps += [step(stage, key) for key in keys]
            else:
                steps.append(step(stage))
        steps += [step(stage) for stage in take(len(definition.design.stages))]
        per_task = take(len(definition.per_task))
        steps += [step(stage, key) for key in keys for stage in per_task]
        steps += [step(stage) for stage in resolved]
        return tuple(steps)


class _StageFile(Contract):
    stages: FrozenMap[Id, StageDef]


def read_yaml(root: Path, path: str) -> dict[str, Any]:
    try:
        with (root / path).open(encoding="utf-8") as stream:
            value = yaml.load(stream, Loader=_Loader)
    except FileNotFoundError:
        raise RegistryError("missing_file", path) from None
    except _YamlError as error:
        raise RegistryError(str(error), path) from None
    except (yaml.YAMLError, UnicodeError):
        raise RegistryError("invalid_yaml", path) from None
    except OSError:
        raise RegistryError("unreadable_file", path) from None
    if not isinstance(value, dict) or not value:
        raise RegistryError("invalid_document", path)
    return value


def _validate_stage(stage_id: str, stage: StageDef, path: str) -> None:
    max_rounds = 2 if stage_id == "verify" or stage_id == "design_check" else 1
    if stage.on_fail is not None and stage.on_fail.max_rounds > max_rounds:
        raise RegistryError("invalid_contract", path)
    if stage.scope_error is not None and stage.scope_error.max_rounds > 1:
        raise RegistryError("invalid_contract", path)
    if stage.kind == "gate":
        valid_budget = stage.budget is None
    else:
        valid_budget = stage.budget is not None and (
            (stage.budget.max_tokens is not None) == (stage.kind == "llm")
        )
    if not valid_budget:
        raise RegistryError("unbounded_budget", path)
    if stage.write_mode == "read_only" and any(o.name in {"diff", "patch"} for o in stage.all_outputs):
        raise RegistryError("write_not_allowed", path)


def workflow_outputs(stage: StageDef, workflow: str) -> tuple[OutputDef, ...]:
    return stage.outputs + tuple(
        output
        for group in stage.conditional_outputs
        if group.workflow == workflow
        for output in group.outputs
    )


def _validate_safety(registry: Registry, workflow: WorkflowDef, run: tuple[ResolvedStage, ...]) -> None:
    path = f"workflows/{workflow.name}.yaml"
    active = [
        (
            index,
            resolved,
            registry.stages[resolved.stage_id],
            {output.name for output in workflow_outputs(registry.stages[resolved.stage_id], workflow.name)},
        )
        for index, resolved in enumerate(run)
        if not resolved.skipped
    ]
    plans = [index for index, _, _, outputs in active if "plan" in outputs]
    writes = [index for index, _, stage, _ in active if stage.write_mode != "read_only"]
    approvals = [
        index
        for index, resolved, stage, outputs in active
        if stage.kind == "gate" and resolved.scope == Scope.REQUEST and "approval" in outputs
    ]
    final_start = len(run) - len(workflow.final.stages)
    verifies = [
        index
        for index, resolved, stage, outputs in active
        if index >= final_start
        and resolved.scope == Scope.REQUEST
        and stage.kind == "deterministic"
        and "verify" in outputs
    ]
    merges = [index for index, _, _, outputs in active if "merge_receipt" in outputs]
    lessons = [index for index, _, _, outputs in active if "lessons" in outputs]
    if (
        not plans
        or not writes
        or not any(plan < gate < min(writes) for plan in plans for gate in approvals)
        or not verifies
        or not merges
        or any(
            not any(verify < gate <= merge for verify in verifies for gate in approvals) for merge in merges
        )
        or any(not any(merge < lesson for merge in merges) for lesson in lessons)
    ):
        raise RegistryError("missing_required_stage", path)
    design_start = len(workflow.planning) + len(workflow.after_plan)
    design_end = design_start + len(workflow.design.stages)
    design_work = [
        index for index, _, stage, _ in active if design_start <= index < design_end and stage.kind != "gate"
    ]
    implementations = [
        index for index, resolved, _, outputs in active if resolved.scope == Scope.TASK and "diff" in outputs
    ]
    if design_work and not (
        implementations
        and any(max(design_work) < gate < design_end and gate < min(implementations) for gate in approvals)
    ):
        raise RegistryError("missing_required_stage", path)


def _validate_routes(registry: Registry, workflow: WorkflowDef, run: tuple[ResolvedStage, ...]) -> None:
    preceding: set[str] = set()
    for resolved in run:
        if resolved.skipped:
            continue
        stage = registry.stages[resolved.stage_id]
        if stage.kind != "gate":
            preceding.add(resolved.stage_id)
        for failure in (None if workflow.generated else stage.on_fail, stage.scope_error):
            if failure is not None and failure.route not in preceding:
                raise RegistryError("invalid_route", f"workflows/{workflow.name}.yaml")


def _validate_workflow(registry: Registry, workflow: WorkflowDef) -> None:
    path = f"workflows/{workflow.name}.yaml"
    stage_ids = (
        workflow.planning
        + workflow.after_plan
        + workflow.design.stages
        + workflow.per_task
        + workflow.final.stages
    )
    if any(stage_id not in registry.stages for stage_id in stage_ids):
        raise RegistryError("unknown_stage", path)
    if any(stage_id not in workflow.final.stages for stage_id in workflow.final.when):
        raise RegistryError("unknown_stage", path)
    if any(stage_id not in workflow.planning for stage_id in workflow.planning_when):
        raise RegistryError("unknown_stage", path)
    if len({source.name for source in workflow.request_sources}) != len(workflow.request_sources):
        raise RegistryError("invalid_contract", path)
    for stage_id in stage_ids:
        stage = registry.stages[stage_id]
        authored = {output.name for output in workflow_outputs(stage, workflow.name)} & _AUTHORED
        intake_exception = (
            workflow.name == "scaffold-design"
            and stage_id == "intake"
            and stage.kind == "llm"
            and authored <= {"requirements", "acceptance"}
        )
        if authored and not intake_exception and (stage.kind == "deterministic") != workflow.generated:
            raise RegistryError("invalid_contract", path)
    branches: list[tuple[RequestFlags, tuple[ResolvedStage, ...]]] = []
    for ui, backend, baseline in product((False, True), repeat=3):
        flags = RequestFlags(
            touches_ui=ui, touches_backend=backend, has_approved_baseline=baseline, design_choice="auto"
        )
        if workflow.name == "ui-feature" and not ui:
            continue
        run = registry.resolve(workflow.name, flags)
        keys = [(stage.stage_id, stage.scope) for stage in run]
        if len(set(keys)) != len(keys):
            raise RegistryError("cycle", path)
        _validate_safety(registry, workflow, run)
        branches.append((flags, run))
    for flags, run in branches:
        available = {
            source.name
            for source in workflow.request_sources
            if (source.origin != "approved_baseline" or flags.has_approved_baseline)
            and (source.when is None or registry.condition(source.when, workflow.name, flags))
        }
        final_start = len(run) - len(workflow.final.stages)
        for index, resolved in enumerate(run):
            if index == final_start:
                # Worker prepares a candidate only from accepted task outputs.
                if not {"diff", "handoff", "checkpoint"} <= available:
                    raise RegistryError("missing_input_source", path)
                available.add("candidate")
                if workflow.baseline_from_base and "repo_base" in available:
                    available.add("baseline")
            if resolved.skipped:
                continue
            stage = registry.stages[resolved.stage_id]
            if any(name.split(".")[0] not in available for name in stage.inputs):
                raise RegistryError("missing_input_source", "workflows/stages.yaml")
            outputs = workflow_outputs(stage, workflow.name)
            available.update(output.name for output in outputs)
            # Design approval freezes the prototype into the browser QA baseline.
            if stage.kind == "gate" and "prototype" in stage.inputs:
                available.add("baseline")
        _validate_routes(registry, workflow, run)


def load_registry(root: Path) -> Registry:
    paths = (
        "workflows/stages.yaml",
        *(
            f"workflows/{name}.yaml"
            for name in (
                "small-change",
                "feature",
                "bugfix",
                "refactor",
                "ui-feature",
                "scaffold",
            )
        ),
    )
    optional_workflow = "workflows/scaffold-design.yaml"
    if (root / optional_workflow).exists():
        paths += (optional_workflow,)
    parsed = {path: read_yaml(root, path) for path in paths}
    try:
        stages = _StageFile.model_validate(parsed[paths[0]]).stages
    except ValidationError as error:
        code = (
            "unbounded_budget"
            if any("budget" in item["loc"] for item in error.errors())
            else "invalid_contract"
        )
        raise RegistryError(code, paths[0]) from None
    workflows: dict[str, WorkflowDef] = {}
    for path in paths[1:]:
        try:
            workflow = WorkflowDef.model_validate(parsed[path])
        except ValidationError:
            raise RegistryError("invalid_contract", path) from None
        if workflow.name != Path(path).stem:
            raise RegistryError("invalid_contract", path)
        workflows[workflow.name] = workflow
    for stage_id, stage in stages.items():
        _validate_stage(stage_id, stage, paths[0])
        for group in stage.conditional_outputs:
            if group.workflow not in workflows:
                raise RegistryError("unknown_workflow", paths[0])
        for failure in (stage.on_fail, stage.scope_error):
            if failure is not None and failure.route not in stages:
                raise RegistryError("invalid_route", paths[0])
    classes: dict[str, tuple[str, str]] = {}
    for stage in stages.values():
        for output in stage.all_outputs:
            owner = output.owner
            if stage.kind == "deterministic" and owner == "worker" and output.name in _AUTHORED:
                owner = "llm"  # cùng loại output; _validate_workflow giữ mỗi bên ở đúng workflow
            signature = (output.classification, owner)
            if output.name in classes and classes[output.name] != signature:
                raise RegistryError("invalid_contract", paths[0])
            classes[output.name] = signature
    parsed["workflows/routes.yaml"] = read_yaml(root, "workflows/routes.yaml")
    registry = Registry(
        stages=stages,
        workflows=workflows,
        digest=hashlib.sha256(canonical_json(parsed)).hexdigest(),
        route_rules=load_rules(root, stages),
    )
    for workflow in registry.workflows.values():
        _validate_workflow(registry, workflow)
    return registry
