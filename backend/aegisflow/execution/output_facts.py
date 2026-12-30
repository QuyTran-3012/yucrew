"""Tạo dữ kiện artifact từ dữ liệu worker đã giữ."""

from collections.abc import Mapping, Sequence
from typing import Any, Literal

from aegisflow.context.config import ContextConfig
from aegisflow.context.outputs import OutputFacts
from aegisflow.context.skills import RepoSkill, missing_skills, select_skills
from aegisflow.contracts.artifacts import Acceptance, Skill, Stack
from aegisflow.contracts.entities import Scope
from aegisflow.execution.adapter import StageInput
from aegisflow.orchestration.registry import Registry
from aegisflow.runtime.diff import WorkDiff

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
        for stage_id in stages:
            stage = registry.stages[stage_id]
            if stage.kind != "llm" or stage.scope != Scope.TASK:
                continue
            selection = select_skills(
                stage_id,
                config,
                stack,
                tuple(task["allowed_files"]),
                request_tags,
                repo_skills,
                project_id=project_id,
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
) -> OutputFacts:
    """Acceptance phải hoàn tất trước khi tạo facts cho plan."""
    if kind == "acceptance":
        return OutputFacts(producers=PRODUCERS)
    if kind == "plan":
        if not isinstance(draft, dict) or acceptance is None:
            raise ValueError("missing plan inputs")
        return OutputFacts(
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
            ),
            missing_skills=missing_skills(stack, config),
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
