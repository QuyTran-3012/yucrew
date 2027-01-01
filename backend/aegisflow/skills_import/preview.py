"""Dự báo số skill mà không sửa cấu hình."""

from typing import Literal

from pydantic import Field

from aegisflow.context.config import ContextConfig, Skill
from aegisflow.context.skills import most_skills, possible_skills
from aegisflow.contracts.base import Contract
from aegisflow.contracts.skills import MAX_STAGE_SKILLS


class StageCount(Contract):
    stage: str
    projectId: str | None
    leftOut: tuple[str, ...] = ()
    now: int
    after: int
    limit: int = Field(default=MAX_STAGE_SKILLS, ge=MAX_STAGE_SKILLS, le=MAX_STAGE_SKILLS)


class SkillImportPreview(Contract):
    perStage: tuple[StageCount, ...]
    blocked: tuple[
        Literal["skill_limit", "dangerous", "same_name", "mcp_not_supported", "stale_revision"], ...
    ]
    pullRequests: int


def preview(
    config: ContextConfig,
    extra: Skill,
    stages: tuple[str, ...],
    projects: tuple[str | None, ...],
    *,
    kind: Literal["skill", "plugin", "mcp"],
    dangerous: bool = False,
    stale: bool = False,
    same_name: bool = False,
    pull_requests: int = 0,
    extras: tuple[Skill, ...] | None = None,
) -> SkillImportPreview:
    additions = (extra,) if extras is None else extras
    extended = config.model_copy(update={"skills": (*config.skills, *additions)})
    counts = tuple(
        StageCount(
            stage=stage,
            projectId=project,
            now=most_skills(stage, config, project),
            after=most_skills(stage, extended, project),
            leftOut=tuple(
                item.id
                for item in possible_skills(stage, extended, project).skipped
                if item.reason == "over_limit"
            ),
        )
        for stage in stages
        for project in projects
    )
    blocked: list[
        Literal["skill_limit", "dangerous", "same_name", "mcp_not_supported", "stale_revision"]
    ] = []
    if dangerous:
        blocked.append("dangerous")
    names = [item.id.casefold() for item in additions]
    if (
        same_name
        or len(names) != len(set(names))
        or any(skill.id.casefold() in names for skill in config.skills)
    ):
        blocked.append("same_name")
    if kind == "mcp":
        blocked.append("mcp_not_supported")
    if stale:
        blocked.append("stale_revision")
    return SkillImportPreview(perStage=counts, blocked=tuple(blocked), pullRequests=pull_requests)
