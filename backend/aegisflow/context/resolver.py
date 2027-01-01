"""Dựng bản kê quyền và nguồn cho một stage."""

import hashlib
from collections.abc import Mapping
from typing import Literal

from aegisflow.context.config import ContextConfig, Profile, Script
from aegisflow.context.rules import RuleInvalid, excluded_optional, find_conflicts
from aegisflow.context.skills import (
    RepoSkill,
    RepoSkills,
    SelectedSkill,
    SkillBlocked,
    missing_skills,
    select_skills,
)
from aegisflow.context.sources import SourceBundle
from aegisflow.contracts.artifacts import ContextPack, MissingSkill, PlanTask, Stack
from aegisflow.contracts.base import Contract, canonical_json
from aegisflow.contracts.skills import Fact
from aegisflow.orchestration.registry import Registry


class ResolveBlocked(ValueError):
    def __init__(self, code: str, items: tuple[str, ...]):
        self.code = code
        self.items = items
        super().__init__(code)


class ManifestRule(Contract):
    path: str
    start: int
    end: int
    sha256: str
    reason: str
    required: bool


class ManifestSkip(Contract):
    kind: str
    id: str
    reason: str


class StageManifest(Contract):
    stage_id: str
    kind: str
    role: str
    cli: str | None
    model_tier: str | None
    profile: Profile
    tools: tuple[str, ...]
    commands: str
    network: str
    write: str
    rules: tuple[ManifestRule, ...]
    skills: tuple[SelectedSkill, ...]
    scripts: tuple[Script, ...]
    skipped: tuple[ManifestSkip, ...]
    missing_skills: tuple[MissingSkill, ...]
    digest: str


def resolve(
    stage_id: str,
    registry: Registry,
    config: ContextConfig,
    pack: ContextPack,
    sources: SourceBundle,
    task: PlanTask | None,
    *,
    request_tags: frozenset[Literal["api", "db", "ui"]],
    repo_skills: RepoSkills | tuple[RepoSkill, ...],
    certified: frozenset[tuple[str, str]],
    cli: str | None = None,
    project_id: str | None = None,
    plan_files: tuple[str, ...] | None = None,
    selection_files: tuple[str, ...] | None = None,
    selection_stack: Stack | None = None,
    facts: Mapping[Fact, bool] | None = None,
) -> StageManifest:
    stage = registry.stages[stage_id]
    profile = config.profiles[stage_id]
    is_llm = stage.kind == "llm"
    if is_llm:
        assert stage.cli is not None
        mode = "edit" if stage.write_mode == "isolated_copy" else "read"
        chosen = cli or stage.cli.default
        if (chosen, mode) not in certified:
            raise ResolveBlocked("cli_not_certified", (chosen, mode))
        cli = chosen
        if (stage.write_mode == "isolated_copy") != (profile.write == "isolated_copy"):
            raise ResolveBlocked("permission_mismatch", (stage_id,))
    else:
        cli = None
    unavailable = tuple(sorted(item.path for item in sources.skipped if item.required))
    if unavailable:
        raise ResolveBlocked("rule_unavailable", unavailable)
    try:
        conflicts = find_conflicts(sources)
        excluded = set(excluded_optional(sources))
    except RuleInvalid as error:
        raise ResolveBlocked(error.code, (f"{error.path}:{error.line}",)) from None
    if conflicts:
        raise ResolveBlocked(
            "rule_conflict",
            tuple(
                f"{location.path}:{location.line}" for conflict in conflicts for location in conflict.sources
            ),
        )
    repo_items = repo_skills.items if isinstance(repo_skills, RepoSkills) else repo_skills
    try:
        selection = (
            select_skills(
                stage_id,
                config,
                selection_stack if selection_stack is not None else pack.stack,
                selection_files if selection_files is not None else task.allowed_files if task else None,
                request_tags,
                repo_items,
                project_id=project_id,
                folder_files=selection_files
                if selection_files is not None
                else task.allowed_files
                if task
                else plan_files,
                facts=facts,
                rejected=repo_skills.rejected if isinstance(repo_skills, RepoSkills) else (),
            )
            if is_llm
            else None
        )
    except SkillBlocked as error:
        raise ResolveBlocked(error.code, error.items) from None
    rules = tuple(
        ManifestRule(
            path=item.path,
            start=item.start,
            end=item.end,
            sha256=item.sha256,
            reason=item.reason,
            required=item.required,
        )
        for item in sorted(sources.items, key=lambda item: (item.path, item.start))
        if item.path not in excluded
    )
    skips = tuple(
        sorted(
            (
                *(ManifestSkip(kind="rule", id=item.path, reason=item.reason) for item in sources.skipped),
                *(ManifestSkip(kind="rule", id=path, reason="conflict") for path in excluded),
                *(
                    ManifestSkip(kind="skill", id=item.id, reason=item.reason)
                    for item in (selection.skipped if selection else ())
                ),
                *(
                    ManifestSkip(kind="repo_skill", id=item.id, reason=item.reason)
                    for item in (repo_skills.rejected if isinstance(repo_skills, RepoSkills) else ())
                ),
            ),
            key=lambda item: (item.kind, item.id, item.reason),
        )
    )
    provisional = StageManifest(
        stage_id=stage_id,
        kind=stage.kind,
        role=stage.role,
        cli=cli,
        model_tier=stage.model_tier,
        profile=profile,
        tools=tuple(sorted(profile.tools)) if is_llm else (),
        commands=profile.commands if is_llm else "none",
        network=profile.network,
        write=profile.write if is_llm else "none",
        rules=rules,
        skills=selection.chosen if selection else (),
        scripts=(),
        skipped=skips,
        missing_skills=missing_skills(pack.stack, config),
        digest="0" * 64,
    )
    digest = hashlib.sha256(
        canonical_json(
            {
                "manifest": provisional.model_dump(mode="json", exclude={"digest"}),
                "config_digest": config.digest,
            }
        )
    ).hexdigest()
    return provisional.model_copy(update={"digest": digest})
