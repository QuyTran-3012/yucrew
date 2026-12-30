"""Chọn và kiểm tra độ phủ của skill."""

import hashlib
import re
from typing import Literal

import yaml
from pydantic import Field

from aegisflow.api.secret_filter import find_secrets
from aegisflow.context.config import Condition, ContextConfig, Skill
from aegisflow.context.globs import overlaps
from aegisflow.context.source_tree import SourceRejected, SourceTree, TreeEntry, is_protected
from aegisflow.context.stack import _PACKAGES, declared_packages
from aegisflow.contracts.artifacts import MissingSkill, Stack
from aegisflow.contracts.base import Contract


def missing_skills(stack: Stack, config: ContextConfig) -> tuple[MissingSkill, ...]:
    mentions = {
        value
        for skill in config.skills
        if skill.available
        for condition in skill.when.values()
        for value in (*condition.deps_any, *condition.signals_any)
    }
    covered = mentions | {_PACKAGES[name][1] for name in mentions if name in _PACKAGES}
    items = {framework.name for framework in stack.framework} | set(stack.ui) | set(stack.db)
    return tuple(
        MissingSkill(stack_item=item, note="Chưa có skill khả dụng phù hợp với công nghệ này.")
        for item in sorted(items - covered)
    )


class RepoSkill(Contract):
    id: str
    sha256: str
    summary: str
    folder: str = Field(default="", exclude_if=lambda value: not value)


class SelectedSkill(Contract):
    id: str
    source: str
    sha256: str
    summary: str
    reason: str
    folder: str = Field(default="", exclude_if=lambda value: not value)


class SkippedSkill(Contract):
    id: str
    reason: str
    folder: str = Field(default="", exclude_if=lambda value: not value)


class SkillSelection(Contract):
    chosen: tuple[SelectedSkill, ...]
    skipped: tuple[SkippedSkill, ...]


class RepoSkills(Contract):
    items: tuple[RepoSkill, ...]
    rejected: tuple[SkippedSkill, ...]


class SkillBlocked(ValueError):
    def __init__(self, code: str, items: tuple[str, ...]):
        self.code = code
        self.items = items
        super().__init__(code)


def check_condition(
    condition: Condition | None,
    packages: frozenset[str],
    task_files: tuple[str, ...] | None,
    request_tags: frozenset[str],
    signals: frozenset[str],
) -> str | None:
    if condition:
        if condition.deps_any and not packages.intersection(condition.deps_any):
            return "deps_any"
        if condition.task_files_any and not any(
            overlaps(file, pattern) for file in task_files or () for pattern in condition.task_files_any
        ):
            return "task_files_any"
        if condition.request_any and not request_tags.intersection(condition.request_any):
            return "request_any"
        if condition.signals_any and not signals.intersection(condition.signals_any):
            return "signals_any"
    return None


def skill_in_project(skill: Skill, project_id: str | None) -> bool:
    return (skill.projects is None or project_id in skill.projects) and (
        skill.repository is None or project_id in skill.repository
    )


def most_skills(
    stage_id: str, config: ContextConfig, project_id: str | None, extra: Skill | None = None
) -> int:
    skills = {skill.id: skill for skill in config.skills}
    if extra is not None:
        skills[extra.id] = extra

    selected: set[str] = set()

    def add(skill: Skill) -> None:
        if skill.id in selected or not skill_in_project(skill, project_id):
            return
        selected.add(skill.id)
        for dependency in skill.requires:
            if dependency in skills:
                add(skills[dependency])

    for skill in skills.values():
        if stage_id in skill.stages:
            add(skill)
    return len(selected)


def select_skills(
    stage_id: str,
    config: ContextConfig,
    stack: Stack,
    task_files: tuple[str, ...] | None,
    request_tags: frozenset[Literal["api", "db", "ui"]],
    repo_skills: tuple[RepoSkill, ...],
    *,
    project_id: str | None = None,
    folder_files: tuple[str, ...] | None = None,
    rejected: tuple[SkippedSkill, ...] = (),
) -> SkillSelection:
    skills = {skill.id: skill for skill in config.skills}
    chosen: dict[str, SelectedSkill] = {}
    skipped: dict[str, SkippedSkill] = {}
    packages = declared_packages(stack)
    signals = {signal.source.rsplit("/", 1)[-1] for signal in stack.signals}
    prefixes = tuple(
        re.split(r"[*?\[]", path, maxsplit=1)[0]
        for path in (folder_files if folder_files is not None else task_files) or ()
    )

    def in_folder(folder: str) -> bool:
        return not folder or bool(prefixes) and all(path.startswith(folder + "/") for path in prefixes)

    def add(skill_id: str, reason: str) -> None:
        if skill_id in chosen:
            return
        skill = skills[skill_id]
        if not skill_in_project(skill, project_id):
            skipped[skill.id] = SkippedSkill(id=skill.id, reason="other_project")
            return
        if skill.repository is not None:
            assert project_id is not None
            folder = skill.repository[project_id]
            replacement = next(
                (item for item in repo_skills if item.id == skill.id and item.folder == folder), None
            )
            if replacement is None:
                reason = next(
                    (item.reason for item in rejected if item.id == skill.id and item.folder == folder),
                    "not_in_repository",
                )
                skipped[skill.id] = SkippedSkill(id=skill.id, reason=reason)
                return
            if not in_folder(folder):
                skipped[skill.id] = SkippedSkill(id=skill.id, reason="task_files_any", folder=folder)
                return
            for dependency in sorted(skill.requires):
                add(dependency, f"required_by:{skill.id}")
            chosen[skill.id] = SelectedSkill(
                id=replacement.id,
                source="repository",
                sha256=replacement.sha256,
                summary=replacement.summary,
                reason=reason,
                folder=folder,
            )
            skipped.pop(skill.id, None)
            return
        candidates = [item for item in repo_skills if item.id == skill.function]
        matching = [item for item in candidates if item.folder and in_folder(item.folder)]
        replacement = max(matching, key=lambda item: len(item.folder), default=None)
        if replacement is None:
            replacement = next((item for item in candidates if not item.folder), None)
        if not replacement and not skill.available:
            raise SkillBlocked("skill_unavailable", (skill.id,))
        for dependency in sorted(skill.requires):
            add(dependency, f"required_by:{skill.id}")
        selected = SelectedSkill(
            id=replacement.id if replacement else skill.id,
            source="repository" if replacement else skill.source.root,
            sha256=replacement.sha256 if replacement else skill.sha256,
            summary=replacement.summary if replacement else skill.summary,
            reason=reason,
            folder=replacement.folder if replacement else "",
        )
        chosen[skill.id] = selected
        skipped.pop(skill.id, None)
        if replacement:
            skipped[skill.id] = SkippedSkill(id=skill.id, reason="replaced_by_repo")

    for skill in sorted(config.skills, key=lambda item: item.id):
        if stage_id not in skill.stages:
            continue
        if not skill_in_project(skill, project_id):
            skipped[skill.id] = SkippedSkill(id=skill.id, reason="other_project")
            continue
        condition = skill.when.get(stage_id)
        reason = check_condition(condition, packages, task_files, request_tags, frozenset(signals))
        if reason:
            if skill.id not in chosen:
                skipped[skill.id] = SkippedSkill(id=skill.id, reason=reason)
        else:
            add(skill.id, "applies")
    if len(chosen) > 6:
        raise SkillBlocked("skill_limit", tuple(sorted(item.id for item in chosen.values())))
    return SkillSelection(
        chosen=tuple(chosen.values()), skipped=tuple(skipped[key] for key in sorted(skipped))
    )


def repo_skill_path(folder: str, skill_id: str) -> str:
    return f"{folder}/.claude/skills/{skill_id}/" if folder else f".claude/skills/{skill_id}/"


def skill_folders(
    paths: tuple[str, ...], manifest_paths: tuple[str, ...] | None = None
) -> set[tuple[str, str]]:
    names = set(paths if manifest_paths is None else manifest_paths)
    result: set[tuple[str, str]] = set()
    for path in paths:
        parts = path.split("/")
        for depth in range(4):
            if len(parts) != depth + 4 or parts[depth : depth + 2] != [".claude", "skills"]:
                continue
            folder, skill_id = "/".join(parts[:depth]), parts[depth + 2]
            if parts[-1] == "SKILL.md" and (
                not folder
                or any(
                    f"{folder}/{name}" in names for name in ("package.json", "pyproject.toml", "Cargo.toml")
                )
            ):
                result.add((folder, skill_id))
    return result


def repo_skills(tree: SourceTree) -> RepoSkills:
    entries = tree.paths()
    folders = skill_folders(
        tuple(entry.path for entry in entries),
        tuple(entry.path for entry in entries if entry.kind == "file"),
    )
    groups: dict[tuple[str, str], list[TreeEntry]] = {key: [] for key in folders}
    for entry in entries:
        parts = entry.path.split("/")
        for depth in range(4):
            if len(parts) >= depth + 4 and parts[depth : depth + 2] == [".claude", "skills"]:
                key = ("/".join(parts[:depth]), parts[depth + 2])
                if key in groups:
                    groups[key].append(entry)
    result: list[RepoSkill] = []
    rejected: list[SkippedSkill] = []
    total = 0
    for (folder, skill_id), group in sorted(groups.items()):
        item, rejection = _read_skill(tree, folder, skill_id, group)
        size = sum(entry.size or 0 for entry in group)
        if item:
            if len(result) >= 100 or total + size > 20 * 1024 * 1024:
                rejected.append(SkippedSkill(id=skill_id, reason="too_large", folder=folder))
            else:
                result.append(item)
                total += size
        if rejection:
            rejected.append(rejection)
    return RepoSkills(items=tuple(result), rejected=tuple(rejected))


def _read_skill(
    tree: SourceTree, folder: str, skill_id: str, entries: list[TreeEntry]
) -> tuple[RepoSkill | None, SkippedSkill | None]:
    prefix = repo_skill_path(folder, skill_id)
    rejected: list[SkippedSkill] = []

    def reject(code: str) -> None:
        rejected.append(SkippedSkill(id=skill_id, reason=code, folder=folder))

    if re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", skill_id) is None:
        reject("name_invalid")
        return None, rejected[0]
    if not any(entry.path == prefix + "SKILL.md" for entry in entries):
        return None, None
    if any(is_protected(entry.path) for entry in entries):
        reject("protected")
        return None, rejected[0]
    if any(entry.kind == "symlink" for entry in entries):
        reject("symlink")
        return None, rejected[0]
    if any(entry.kind == "submodule" for entry in entries):
        reject("submodule")
        return None, rejected[0]
    if sum(entry.size or 0 for entry in entries) > 5 * 1024 * 1024:
        reject("too_large")
        return None, rejected[0]
    paths = tuple(entry.path for entry in sorted(entries, key=lambda item: item.path))
    blobs, refused = tree.read_many(paths, 5 * 1024 * 1024)
    if refused:
        reject(next(iter(refused.values())))
        return None, rejected[0]
    digest = hashlib.sha256()
    description = None
    try:
        for path in paths:
            content = blobs[path]
            if find_secrets(content):
                raise SourceRejected("secret")
            name = path.removeprefix(prefix).encode()
            digest.update(len(name).to_bytes(8, "big") + name + len(content).to_bytes(8, "big") + content)
            if path == prefix + "SKILL.md":
                text = content.decode("utf-8")
                match = re.match(r"\A---\s*\n(.*?)\n---(?:\s*\n|\Z)", text, re.DOTALL)
                front = yaml.safe_load(match.group(1)) if match else None
                if isinstance(front, dict) and isinstance(front.get("description"), str):
                    first = front["description"].strip().partition("\n")[0]
                    description = "".join(c for c in first if c.isprintable())[:160].strip()
    except SourceRejected as error:
        reject(error.code)
        return None, rejected[0]
    except (UnicodeError, yaml.YAMLError):
        reject("binary")
        return None, rejected[0]
    if description:
        return RepoSkill(id=skill_id, sha256=digest.hexdigest(), summary=description, folder=folder), None
    else:
        reject("no_description")
        return None, rejected[0]
