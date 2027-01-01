"""Cấu hình quyền, skill và prompt đã kiểm tra."""

import hashlib
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, ValidationError

from aegisflow.contracts.base import Contract, FrozenMap, Id, Sha256, canonical_json
from aegisflow.contracts.skills import Fact
from aegisflow.design.errors import DesignRejected
from aegisflow.design.ui_config import load_ui
from aegisflow.orchestration.registry import Registry, RegistryError, read_yaml
from aegisflow.quality.scripts import CheckScript, CommandCheck


class ConfigError(ValueError):
    def __init__(self, code: str, path: str):
        self.code = code
        self.path = path
        super().__init__(f"{code}: {path}")


class Profile(Contract):
    read: Literal["declared_inputs", "task_scope"]
    write: Literal["none", "output_only", "isolated_copy"]
    tools: tuple[Literal["read_file", "run_command", "write_file"], ...]
    commands: Literal["none", "approved", "sandbox_free"]
    network: Literal["none"]


class Permissions(Contract):
    profiles: FrozenMap[Id, Profile]
    stages: FrozenMap[Id, Id]


class Condition(Contract):
    deps_any: tuple[str, ...] = ()
    task_files_any: tuple[str, ...] = ()
    request_any: tuple[Literal["api", "db", "ui"], ...] = ()
    signals_any: tuple[str, ...] = ()
    facts_any: tuple[Fact, ...] = Field(default=(), exclude_if=lambda value: not value)


class SkillSource(Contract):
    root: Id
    path: Id


class Skill(Contract):
    id: Id
    function: Id
    stages: tuple[Id, ...]
    when: FrozenMap[Id, Condition]
    requires: tuple[Id, ...]
    order: FrozenMap[Id, Annotated[int, Field(strict=True, ge=1)]] = Field(
        default_factory=dict, validate_default=True, exclude_if=lambda value: not value
    )
    source: SkillSource
    sha256: Sha256
    summary: Annotated[str, Field(min_length=1, max_length=160, pattern=r"^[^\r\n]+$")]
    available: bool = False
    reason: Literal["root_missing"] | None = None
    projects: tuple[Id, ...] | None = Field(default=None, exclude_if=lambda value: value is None)
    repository: FrozenMap[Id, str] | None = Field(default=None, exclude_if=lambda value: value is None)
    source_url: str | None = Field(default=None, exclude_if=lambda value: value is None)
    commit: str | None = Field(default=None, exclude_if=lambda value: value is None)
    archive_digest: Sha256 | None = Field(default=None, exclude_if=lambda value: value is None)


class Skills(Contract):
    skills: tuple[Skill, ...]


class Argument(Contract):
    type: Literal["string", "integer", "path"]
    required: bool


class Script(Contract):
    id: Id
    argv: tuple[str, ...] = Field(min_length=1)
    sha256: Sha256
    args: FrozenMap[Id, Argument]
    profile: Id


class Scripts(Contract):
    scripts: FrozenMap[Id, Script | CheckScript | CommandCheck]


class KnowledgeStage(Contract):
    max_tokens: Annotated[int, Field(gt=0)]


class Knowledge(Contract):
    stages: FrozenMap[Id, KnowledgeStage]


class ContextConfig(Contract):
    profiles: FrozenMap[Id, Profile]
    skills: tuple[Skill, ...]
    scripts: FrozenMap[Id, Script]
    prompts: FrozenMap[Id, str]
    digest: Sha256
    # Nằm ngoài `digest`: truy hồi tắt thì manifest không đổi. Version được đánh giá có tính phần này.
    knowledge: FrozenMap[Id, KnowledgeStage] = Field(default_factory=dict)


def skill_digest(directory: Path) -> str:
    digest = hashlib.sha256()
    total = 0
    if directory.is_symlink() or not directory.is_dir():
        raise ConfigError("skill_missing", "skill")
    for path in sorted(directory.rglob("*")):
        if path.is_symlink():
            raise ConfigError("skill_symlink", "skill")
        if path.is_file():
            total += path.stat().st_size
            if total > 5 * 1024 * 1024:
                raise ConfigError("skill_too_large", "skill")
            name = path.relative_to(directory).as_posix().encode()
            content = path.read_bytes()
            digest.update(len(name).to_bytes(8, "big") + name + len(content).to_bytes(8, "big") + content)
    return digest.hexdigest()


def _load(root: Path, path: str, model: type[Contract]) -> tuple[dict, Contract]:
    try:
        data = read_yaml(root, path)
        return data, model.model_validate(data)
    except RegistryError as error:
        raise ConfigError(error.code, path) from None
    except ValidationError:
        raise ConfigError("invalid_contract", path) from None


def _inside(root: Path, path: str) -> Path:
    relative = Path(path)
    if relative.is_absolute() or ".." in relative.parts:
        raise ConfigError("invalid_path", "config")
    target = root / relative
    if not target.resolve().is_relative_to(root.resolve()):
        raise ConfigError("invalid_path", "config")
    return target


def load_context_config(root: Path, registry: Registry, skill_roots: Mapping[str, Path]) -> ContextConfig:
    permission_data, permission_model = _load(root, "config/permissions.yaml", Permissions)
    skill_data, skill_model = _load(root, "config/skills.yaml", Skills)
    script_data, script_model = _load(root, "config/scripts.yaml", Scripts)
    _, knowledge = _load(root, "config/knowledge.yaml", Knowledge)
    assert isinstance(permission_model, Permissions)
    assert isinstance(skill_model, Skills)
    assert isinstance(script_model, Scripts)
    assert isinstance(knowledge, Knowledge)
    if any(key not in registry.stages or registry.stages[key].kind != "llm" for key in knowledge.stages):
        raise ConfigError("unknown_stage", "config/knowledge.yaml")
    if set(permission_model.stages) - set(registry.stages):
        raise ConfigError("unknown_stage", "config/permissions.yaml")
    if set(registry.stages) - set(permission_model.stages):
        raise ConfigError("missing_profile", "config/permissions.yaml")
    profiles = {}
    for stage_id, stage in registry.stages.items():
        name = permission_model.stages[stage_id]
        if name not in permission_model.profiles:
            raise ConfigError("unknown_profile", "config/permissions.yaml")
        profile = permission_model.profiles[name]
        if stage.kind != "llm" and profile.tools:
            raise ConfigError("stage_tools", "config/permissions.yaml")
        if stage.write_mode == "read_only" and "write_file" in profile.tools:
            raise ConfigError("write_tool", "config/permissions.yaml")
        if stage.write_mode == "read_only" and profile.write != "none":
            raise ConfigError("profile_too_wide", "config/permissions.yaml")
        profiles[stage_id] = profile
    skills = []
    ids = [skill.id for skill in skill_model.skills]
    if len(set(ids)) != len(ids):
        raise ConfigError("duplicate_skill", "config/skills.yaml")
    for skill in skill_model.skills:
        if any(dep not in ids for dep in skill.requires):
            raise ConfigError("unknown_skill", "config/skills.yaml")
        if (
            set(skill.stages) - set(registry.stages)
            or set(skill.when) - set(skill.stages)
            or set(skill.order) - set(skill.stages)
        ):
            raise ConfigError("unknown_stage", "config/skills.yaml")
        if skill.repository is not None:
            if skill.source.root == "added":
                configured = skill_roots.get("added")
                if configured is None or skill_digest(_inside(configured, skill.source.path)) != skill.sha256:
                    raise ConfigError("skill_changed", "config/skills.yaml")
            skills.append(skill.model_copy(update={"available": False, "reason": None}))
            continue
        configured = skill_roots.get(skill.source.root)
        if configured is None:
            skills.append(skill.model_copy(update={"available": False, "reason": "root_missing"}))
        else:
            directory = _inside(configured, skill.source.path)
            if skill_digest(directory) != skill.sha256:
                raise ConfigError("skill_changed", "config/skills.yaml")
            skills.append(skill.model_copy(update={"available": True, "reason": None}))
    pending = {skill.id: set(skill.requires) for skill in skills}
    while pending:
        ready = {key for key, deps in pending.items() if not deps}
        if not ready:
            raise ConfigError("skill_cycle", "config/skills.yaml")
        pending = {key: deps - ready for key, deps in pending.items() if key not in ready}
    for key, script in script_model.scripts.items():
        if isinstance(script, CheckScript | CommandCheck):
            if key != script.id:
                raise ConfigError("invalid_contract", "config/scripts.yaml")
            continue
        if key != script.id or script.profile not in permission_model.profiles:
            raise ConfigError("invalid_contract", "config/scripts.yaml")
        file = _inside(root, script.argv[0])
        if not file.is_file() or hashlib.sha256(file.read_bytes()).hexdigest() != script.sha256:
            raise ConfigError("script_changed", "config/scripts.yaml")
    prompts = {}
    prompt_dir = root / "prompts/stages"
    expected = {key for key, stage in registry.stages.items() if stage.kind == "llm"}
    if {path.stem for path in prompt_dir.glob("*.md")} != expected:
        raise ConfigError("prompt_set", "prompts/stages")
    prompt_hashes = {}
    for key in sorted(expected):
        content = (prompt_dir / f"{key}.md").read_bytes()
        try:
            prompts[key] = content.decode("utf-8")
        except UnicodeError:
            raise ConfigError("invalid_prompt", "prompts/stages") from None
        prompt_hashes[key] = hashlib.sha256(content).hexdigest()
    digest_data = {
        "permissions": permission_data,
        "skills": skill_data,
        "scripts": script_data,
        "prompts": prompt_hashes,
        "registry": registry.digest,
    }
    ui_dir = root / "config/ui"
    ui_digests = {}
    for path in sorted(ui_dir.glob("*.yaml")):
        relative = f"config/ui/{path.name}"
        try:
            config = load_ui(root, path.stem)
            if config is None:
                raise DesignRejected("ui_config_invalid")
        except DesignRejected:
            raise ConfigError("ui_config_invalid", relative) from None
        ui_digests[path.stem] = config.digest
    if ui_digests:
        digest_data["ui"] = ui_digests
    digest = hashlib.sha256(canonical_json(digest_data)).hexdigest()
    return ContextConfig(
        profiles=profiles,
        skills=tuple(skills),
        scripts={key: script for key, script in script_model.scripts.items() if isinstance(script, Script)},
        prompts=prompts,
        digest=digest,
        knowledge=knowledge.stages,
    )
