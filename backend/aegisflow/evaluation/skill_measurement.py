"""Skill group definitions and validation for offline measurements."""

from pathlib import Path
from shutil import copy2, copytree

import yaml

from aegisflow.contracts.base import Contract


class SkillGroup(Contract):
    stage: str
    skills: tuple[str, ...]
    tasks: tuple[str, ...]


class SkillGroups(Contract):
    groups: dict[str, SkillGroup]


class SkillGroupError(ValueError):
    pass


def load_skill_groups(root: Path) -> SkillGroups:
    data = yaml.safe_load((Path(__file__).with_name("skill-groups.yaml")).read_text())
    groups = SkillGroups.model_validate(data)
    store = root / "skills/builtin"
    for group in groups.groups.values():
        for skill_id in group.skills:
            skill = store / skill_id / "SKILL.md"
            if not skill.is_file():
                raise SkillGroupError(f"skill_missing:{skill_id}")
    return groups


def require_group(root: Path, name: str) -> SkillGroup:
    groups = load_skill_groups(root)
    group = groups.groups.get(name)
    if group is None:
        raise SkillGroupError("unknown_group")
    if group.stage in {"system_design", "system_design_review"}:
        raise SkillGroupError("stage_missing")
    if not group.tasks:
        raise SkillGroupError("tasks_missing")
    return group


def run_configuration(root: Path, destination: Path, group_name: str, arm: str) -> Path:
    """Create an isolated installation root with only this run's skill config changed."""
    if arm not in {"off", "on"}:
        raise SkillGroupError("invalid_arm")
    group = require_group(root, group_name)
    run_root = destination / "installation"
    run_root.mkdir(mode=0o700)
    copytree(root / "workflows", run_root / "workflows")
    copytree(root / "prompts/stages", run_root / "prompts/stages")
    copytree(root / "config", run_root / "config")
    context_root = run_root / "backend/aegisflow/context"
    context_root.parent.mkdir(parents=True, exist_ok=True)
    copytree(
        root / "backend/aegisflow/context",
        context_root,
        ignore=lambda _path, names: {
            name for name in names if name.startswith("agent_") or name == "__pycache__"
        },
    )
    knowledge_root = run_root / "backend/aegisflow/knowledge"
    knowledge_root.mkdir(parents=True)
    for name in ("search.py", "serve.py", "served.py"):
        copy2(root / "backend/aegisflow/knowledge" / name, knowledge_root / name)
    scripts = yaml.safe_load((run_root / "config/scripts.yaml").read_text())["scripts"]
    for script in scripts.values():
        if "sha256" not in script:
            continue
        source = root / script["argv"][0]
        target = run_root / script["argv"][0]
        target.parent.mkdir(parents=True, exist_ok=True)
        copy2(source, target)
    skills_path = run_root / "config/skills.yaml"
    data = yaml.safe_load(skills_path.read_text())
    unattached = yaml.safe_load((root / "skills/builtin/unattached.yaml").read_text())
    metadata = {item["id"]: item for item in unattached["skills"]}
    configured = {item["id"]: item for item in data["skills"]}
    for position, skill_id in enumerate(group.skills, start=1):
        item = configured.get(skill_id)
        if item is None:
            source = metadata.get(skill_id)
            if source is None:
                raise SkillGroupError(f"skill_config_missing:{skill_id}")
            item = {
                "id": skill_id,
                "function": skill_id,
                "stages": [],
                "when": {},
                "requires": [],
                "source": {"root": "builtin", "path": source["path"]},
                "sha256": source["sha256"],
                "summary": source["summary"],
            }
            data["skills"].append(item)
            configured[skill_id] = item
        item["stages"] = [stage for stage in item["stages"] if stage != group.stage]
        item.get("order", {}).pop(group.stage, None)
        if arm == "on":
            item["stages"].append(group.stage)
            item.setdefault("order", {})[group.stage] = position
    skills_path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True))
    return run_root
