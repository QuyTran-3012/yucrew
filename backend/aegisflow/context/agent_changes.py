"""Chỉ biểu diễn các mục chủ dự án được sửa trong Registry."""

import base64
import hashlib
import re
import unicodedata
from collections.abc import Mapping
from typing import Literal

import yaml
from pydantic import Field

from aegisflow.api.secret_filter import find_secrets
from aegisflow.api.security import MAX_BODY_BYTES
from aegisflow.context.agent_bundle import (
    AgentVersionError,
    Bundle,
    BundleFile,
    bundle_settings,
    materialize,
    safe_path,
)
from aegisflow.context.config import Condition
from aegisflow.context.skills import most_skills
from aegisflow.context.source_tree import is_protected
from aegisflow.contracts.base import Contract, FrozenMap, GitSha, Id, Revision, Sha256
from aegisflow.evaluation.subject import installed_subject
from aegisflow.library.lifecycle import LifecycleError
from aegisflow.library.registry import LibraryCandidate, LibraryChange, policy_for
from aegisflow.orchestration.registry import Minutes, read_yaml
from aegisflow.orchestration.route_rules import Cli
from aegisflow.skills_import.links import ImportFailure
from aegisflow.skills_import.unpack import FOLDER_LIMIT, SourceFile, _canonical, _path

MAX_PROMPT_BYTES = MAX_BODY_BYTES


class AddedSkill(Contract):
    function: Id
    summary: str = Field(min_length=1, max_length=160, pattern=r"^[^\r\n]+$")
    stages: tuple[Id, ...]
    when: FrozenMap[Id, Condition] = Field(default_factory=dict)
    projects: tuple[Id, ...] | None = None
    repository: FrozenMap[Id, str] | None = None
    source_url: str = Field(pattern=r"^https://github\.com/")
    commit: GitSha
    archive_digest: Sha256


class Changes(Contract):
    prompts: FrozenMap[str, str] = Field(default_factory=dict)
    skills: FrozenMap[str, tuple[str, ...]] = Field(default_factory=dict)
    cli_order: FrozenMap[str, tuple[Cli, ...]] = Field(default_factory=dict)
    model_tier: FrozenMap[str, Literal["cheap", "strong", "risk"]] = Field(default_factory=dict)
    token_limit: FrozenMap[str, Revision] = Field(default_factory=dict)
    minutes: FrozenMap[str, Minutes] = Field(default_factory=dict)
    added_skills: FrozenMap[Id, AddedSkill] = Field(default_factory=dict, exclude_if=lambda value: not value)
    # Bỏ khi trống để bản nháp cũ giữ nguyên từng byte.
    library: FrozenMap[Literal["global"], LibraryChange] = Field(
        default_factory=dict, exclude_if=lambda value: not value
    )


def _safety(stages: dict) -> dict:
    return {
        key: {name: value for name, value in item.items() if name not in ("budget", "cli", "model_tier")}
        for key, item in stages.items()
    }


def apply_changes(
    bundle: Bundle,
    changes: Changes,
    library: LibraryCandidate | None = None,
    added: Mapping[str, tuple[SourceFile, ...]] | None = None,
) -> Bundle:
    from aegisflow.execution import claude_build

    change = changes.library.get("global")
    if (change is None) != (library is None):
        raise AgentVersionError("snapshot_invalid")
    if change is not None and library is not None:
        try:
            expected = policy_for(change)
        except LifecycleError:
            raise AgentVersionError("snapshot_invalid") from None
        if library.policy != expected:
            raise AgentVersionError("snapshot_invalid")
    base = materialize(bundle)
    registry = base.registry
    if registry.route_rules is None:
        raise AgentVersionError("snapshot_invalid")
    files = {item.path: item for item in bundle.files}
    stages = read_yaml(base.root, "workflows/stages.yaml")
    skills = read_yaml(base.root, "config/skills.yaml")
    routes = read_yaml(base.root, "workflows/routes.yaml")
    safety = _safety(stages["stages"])
    known = {skill.id: skill for skill in base.config.skills}

    def write(path: str, data: dict) -> None:
        files[path] = BundleFile(
            path=path, encoding="utf-8", data=yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
        )

    supplied = added or {}
    if set(supplied) != set(changes.added_skills):
        raise AgentVersionError("snapshot_invalid")
    if len({key.casefold() for key in changes.added_skills}) != len(changes.added_skills):
        raise AgentVersionError("same_name")
    for key, item in changes.added_skills.items():
        prefix = f"skills/added/{key}/".casefold()
        if (
            any(key.casefold() == name.casefold() for name in known)
            or any(path.casefold().startswith(prefix) for path in files)
            or any(f"{path}/".casefold().startswith(prefix) for path in bundle.skill_directories)
        ):
            raise AgentVersionError("same_name")
        try:
            if (
                len(safe_path(key).parts) != 1
                or len(key) > 128
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", key)
            ):
                raise ValueError
            entries = tuple(sorted(supplied[key], key=lambda value: value.path))
            parts = [_path(entry.path) for entry in entries]
            if any(len(part.encode()) > 255 for path in parts for part in path):
                raise ValueError
            names = ["/".join(path) for path in parts]
            if (
                not entries
                or any(len(name.encode()) > 4096 for name in names)
                or len(entries) > 200
                or len({unicodedata.normalize("NFC", name).casefold() for name in names}) != len(names)
                or sum(len(entry.data) for entry in entries) > FOLDER_LIMIT
                or hashlib.sha256(_canonical(entries)).hexdigest() != item.archive_digest
                or any(
                    stage not in registry.stages or registry.stages[stage].kind != "llm"
                    for stage in item.stages
                )
                or len(set(item.stages)) != len(item.stages)
                or set(item.when) - set(item.stages)
            ):
                raise ValueError
            digest = hashlib.sha256()
            for entry in entries:
                name = entry.path.encode()
                if is_protected(entry.path) or find_secrets(name) or find_secrets(entry.data):
                    raise ValueError
                digest.update(
                    len(name).to_bytes(8, "big") + name + len(entry.data).to_bytes(8, "big") + entry.data
                )
                path = f"skills/added/{key}/{entry.path}"
                if path in files:
                    raise ValueError
                files[path] = BundleFile(
                    path=path, encoding="base64", data=base64.b64encode(entry.data).decode()
                )
            entry_data = item.model_dump(mode="json", exclude={"projects", "repository"}, exclude_none=True)
            entry_data.update(
                id=key, requires=[], source={"root": "added", "path": key}, sha256=digest.hexdigest()
            )
            if item.projects is not None:
                entry_data["projects"] = list(item.projects)
            if item.repository is not None:
                entry_data["repository"] = dict(item.repository)
            skills["skills"].append(entry_data)
        except (ValueError, KeyError, ImportFailure):
            raise AgentVersionError("snapshot_invalid") from None
    for stage, prompt in changes.prompts.items():
        if (
            stage not in base.config.prompts
            or not prompt.strip()
            or len(prompt.encode()) > MAX_PROMPT_BYTES
            or find_secrets(prompt.encode())
        ):
            raise AgentVersionError("snapshot_invalid")
        path = f"prompts/stages/{stage}.md"
        files[path] = BundleFile(path=path, encoding="utf-8", data=prompt)
    for stage, enabled in changes.skills.items():
        if (
            stage not in base.config.prompts
            or len(set(enabled)) != len(enabled)
            or any(key not in known or not known[key].available for key in enabled)
        ):
            raise AgentVersionError("snapshot_invalid")
        for skill in skills["skills"]:
            if stage in skill["stages"] and skill["id"] not in enabled:
                skill["stages"].remove(stage)
                skill["when"].pop(stage, None)
            elif stage not in skill["stages"] and skill["id"] in enabled:
                skill["stages"].append(stage)
    for role, order in changes.cli_order.items():
        targets = [stage for stage in registry.stages.values() if stage.kind == "llm" and stage.role == role]
        if (
            not targets
            or not order
            or len(set(order)) != len(order)
            or any(
                (cli, "edit" if stage.write_mode == "isolated_copy" else "read") not in claude_build.CERTIFIED
                for stage in targets
                for cli in order
            )
        ):
            raise AgentVersionError("snapshot_invalid")
        routes["roles"][role]["cli"] = list(order)
        for key, stage in registry.stages.items():
            if stage.kind == "llm" and stage.role == role:
                stages["stages"][key]["cli"]["default"] = order[0]
    for role, tier in changes.model_tier.items():
        rule = registry.route_rules.roles.get(role)
        if rule is None or (rule.tier == "risk") != (tier == "risk"):
            raise AgentVersionError("snapshot_invalid")
        routes["roles"][role]["tier"] = tier
        for key, stage in registry.stages.items():
            if stage.kind == "llm" and stage.role == role and tier != "risk":
                stages["stages"][key]["model_tier"] = tier
    for key, value in changes.token_limit.items():
        if key not in base.config.prompts:
            raise AgentVersionError("snapshot_invalid")
        for workflow in registry.workflows.values():
            members = (
                *workflow.planning,
                *workflow.after_plan,
                *workflow.design.stages,
                *workflow.per_task,
                *workflow.final.stages,
            )
            if (
                key in members
                and workflow.budget is not None
                and workflow.budget.max_tokens is not None
                and value > workflow.budget.max_tokens
            ):
                raise AgentVersionError("snapshot_invalid")
        stages["stages"][key]["budget"]["max_tokens"] = value
    for key, value in changes.minutes.items():
        if key not in registry.stages or registry.stages[key].budget is None:
            raise AgentVersionError("snapshot_invalid")
        stages["stages"][key]["budget"]["max_minutes"] = value
    if _safety(stages["stages"]) != safety:
        raise AgentVersionError("snapshot_invalid")
    if changes.skills or changes.added_skills:
        write("config/skills.yaml", skills)
    if changes.cli_order or changes.model_tier:
        write("workflows/routes.yaml", routes)
    if changes.cli_order or changes.model_tier or changes.token_limit or changes.minutes:
        write("workflows/stages.yaml", stages)
    roots = tuple(sorted(set(bundle.skill_root_names) | ({"added"} if changes.added_skills else set())))
    edited = bundle.model_copy(
        update={"files": tuple(files[key] for key in sorted(files)), "skill_root_names": roots}
    )
    loaded = materialize(edited, verify_subject=False)
    if changes.added_skills:
        projects: set[str | None] = {None}
        for skill in loaded.config.skills:
            projects.update(skill.projects or ())
            projects.update(skill.repository or ())
        for stage in {stage for item in changes.added_skills.values() for stage in item.stages}:
            for project in projects:
                before = most_skills(stage, base.config, project)
                after = most_skills(stage, loaded.config, project)
                if after > 6 and after > before:
                    raise AgentVersionError("skill_limit")
    if (
        loaded.config.profiles != base.config.profiles
        or loaded.config.scripts != base.config.scripts
        or loaded.config.knowledge != base.config.knowledge
        or loaded.registry.workflows != base.registry.workflows
        or any(
            stage.model_dump(exclude={"budget", "cli", "model_tier"})
            != base.registry.stages[key].model_dump(exclude={"budget", "cli", "model_tier"})
            for key, stage in loaded.registry.stages.items()
        )
    ):
        raise AgentVersionError("snapshot_invalid")
    if library is not None:
        from aegisflow.context.agent_versions import with_library

        return with_library(edited, library.files, library.policy, loaded_base=loaded)
    subject = installed_subject(
        loaded.config,
        bundle_settings(edited, loaded.root),
        executables=tuple(sorted(item.path for item in edited.files if item.executable)),
        library_policy=edited.library_policy,
    )
    subject = subject.model_copy(update={"compiler": bundle.subject.compiler})
    return edited.model_copy(update={"subject": subject})
