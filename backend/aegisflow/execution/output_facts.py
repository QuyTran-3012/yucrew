"""Tạo dữ kiện artifact từ dữ liệu worker đã giữ."""

from collections.abc import Mapping, Sequence
from typing import Any, Literal

from aegisflow.context.config import ContextConfig
from aegisflow.context.outputs import OutputFacts
from aegisflow.context.skills import RepoSkill, missing_skills, select_skills
from aegisflow.context.source_tree import SourceTree
from aegisflow.context.stack import detect_stack
from aegisflow.contracts.artifacts import Acceptance, Skill, Stack, SystemDesign, digest_of
from aegisflow.contracts.entities import Scope
from aegisflow.contracts.library import LibraryReleaseContent
from aegisflow.contracts.skills import Fact
from aegisflow.execution.adapter import StageInput
from aegisflow.orchestration.registry import Registry
from aegisflow.runtime.diff import WorkDiff

# Paths inspected at the pinned commit for an existing design system.
DESIGN_SYSTEM_PATHS = (
    "docs/design-system.md",
    "design-system.md",
    "tokens.json",
    "design-tokens.json",
    "src/tokens.json",
    "src/design-tokens.json",
)


def selection_facts(
    stage_input: StageInput, tree: SourceTree, files: tuple[str, ...] | None, *, task_ui: bool | None = None
) -> Mapping[Fact, bool]:
    paths = {entry.path for entry in tree.paths() if entry.kind == "file"}
    facts: dict[Fact, bool] = {
        "ui_change": task_ui if task_ui is not None else stage_input.touches_ui,
        "no_design_system": not bool(paths.intersection(DESIGN_SYSTEM_PATHS)),
    }
    if stage_input.design_scope is not None:
        facts["design_full"] = stage_input.design_scope == "full"
        if stage_input.intake_facts is not None:
            facts["design_large"] = stage_input.intake_facts.large
            facts["data_change"] = stage_input.intake_facts.changes_data
            facts["api_change"] = stage_input.intake_facts.changes_api
    if files and any(path.endswith(".sql") for path in files):
        facts["data_change"] = True
    return facts


PRODUCERS: Mapping[str, str] = {"test": "worker", "manual": "owner"}


def request_tags(stage_input: StageInput) -> frozenset[Literal["api", "db", "ui"]]:
    """Một luật nhãn cho cả lúc lập plan và lúc chạy stage, để hai bên chọn cùng skill."""
    tags: set[Literal["api", "db", "ui"]] = set()
    if stage_input.touches_backend:
        tags.update(("api", "db"))
    if stage_input.touches_ui:
        tags.add("ui")
    return frozenset(tags)


def plan_skills(
    draft_tasks: Sequence[Mapping[str, Any]],
    *,
    config: ContextConfig,
    registry: Registry,
    stack: Stack,
    repo_skills: tuple[RepoSkill, ...],
    request_tags: frozenset[Literal["api", "db", "ui"]],
    workflow: str,
    cli: str,
    project_id: str | None = None,
    tree: SourceTree | None = None,
    stage_input: StageInput | None = None,
) -> Mapping[str, tuple[Skill, ...]]:
    definition = registry.workflows[workflow]
    stages = (
        definition.planning
        + definition.after_plan
        + definition.design.stages
        + definition.per_task
        + definition.final.stages
    )
    result: dict[str, tuple[Skill, ...]] = {}
    for task in draft_tasks:
        chosen = []
        task_stack = detect_stack(tree, tuple(task["allowed_files"])) if tree else stack
        for stage_id in stages:
            stage = registry.stages[stage_id]
            if stage.kind != "llm" or stage.scope != Scope.TASK:
                continue
            selection = select_skills(
                stage_id,
                config,
                task_stack,
                tuple(task["allowed_files"]),
                request_tags,
                repo_skills,
                project_id=project_id,
                facts=selection_facts(
                    stage_input,
                    tree,
                    tuple(task["allowed_files"]),
                    task_ui=task.get("touches_ui") if isinstance(task.get("touches_ui"), bool) else None,
                )
                if tree and stage_input
                else None,
            )
            chosen.extend(
                Skill(
                    id=item.id, stage=stage_id, reason=item.reason, source="auto", cli=cli, sha256=item.sha256
                )
                for item in selection.chosen
            )
        result[task["key"]] = tuple(chosen)
    return result


def build_facts(
    kind: str,
    draft: object,
    *,
    stage_input: StageInput,
    acceptance: Acceptance | None,
    config: ContextConfig,
    registry: Registry,
    stack: Stack,
    repo_skills: tuple[RepoSkill, ...],
    cli: str,
    work_diff: WorkDiff | None = None,
    baseline_digest: str | None = None,
    tree: SourceTree | None = None,
    library: LibraryReleaseContent | None = None,
) -> OutputFacts:
    """Acceptance phải hoàn tất trước khi tạo facts cho plan."""
    if kind == "acceptance":
        return OutputFacts(producers=PRODUCERS)
    if kind == "system_design":
        if stage_input.design_scope not in ("delta", "full") or tree is None:
            raise ValueError("missing design inputs")
        previous = None
        approved = stage_input.artifacts.get("approved_system_design")
        if approved is not None:
            previous = SystemDesign.model_validate_json(approved.content)
        library_stacks = {
            item.metadata.id: item.metadata.supports
            for item in (library.stacks if library is not None else ())
        }
        current_stack = {item.name: item.version for item in stack.framework}
        current_stack.update({name: "present" for name in (*stack.lang, *stack.ui, *stack.db, *stack.test)})
        return OutputFacts(
            design_scope=stage_input.design_scope,
            designer=cli,
            design_library=library_stacks,
            current_stack=current_stack,
            commit_files=tuple(entry.path for entry in tree.paths() if entry.kind == "file"),
            previous_design=previous,
        )
    if kind == "plan":
        if not isinstance(draft, dict) or acceptance is None:
            raise ValueError("missing plan inputs")
        design = (
            SystemDesign.model_validate_json(stage_input.artifacts["system_design"].content)
            if "system_design" in stage_input.artifacts
            else None
        )
        return OutputFacts(
            design=design,
            design_digest=digest_of(design) if design is not None else None,
            base_sha=stage_input.base_sha,
            workflow=stage_input.workflow,
            package_policy="declared-v1",
            config_digest=config.digest,
            plan_version=stage_input.plan_version,
            baseline_digest=baseline_digest,
            acceptance=acceptance,
            task_skills=plan_skills(
                draft["tasks"],
                config=config,
                registry=registry,
                stack=stack,
                repo_skills=repo_skills,
                request_tags=request_tags(stage_input),
                workflow=stage_input.workflow,
                project_id=stage_input.project_id,
                cli=cli,
                tree=tree,
                stage_input=stage_input,
            ),
            missing_skills=missing_skills(stack, config),
        )
    if kind == "system_design_review":
        raw_design = stage_input.artifacts.get("system_design")
        if raw_design is None:
            raise ValueError("missing review design")
        design = SystemDesign.model_validate_json(raw_design.content)
        return OutputFacts(
            design=design,
            design_digest=digest_of(design),
            same_cli=cli == design.designer,
        )
    if kind in {"handoff", "repro", "prototype"}:
        if work_diff is None:
            raise ValueError("missing work diff")
        return OutputFacts(
            task_key=stage_input.task_key,
            snapshot_id=stage_input.snapshot_id,
            changed_files=work_diff.changed_files,
            patch=work_diff.patch,
            file_sha256=work_diff.file_sha256,
        )
    return OutputFacts()
