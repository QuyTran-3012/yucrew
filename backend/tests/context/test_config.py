from pathlib import Path

from aegisflow.context.config import load_context_config
from aegisflow.orchestration.registry import load_registry

ROOT = Path(__file__).resolve().parents[3]


def test_shipped_config_matches_registry():
    registry = load_registry(ROOT)
    config = load_context_config(ROOT, registry, {})
    assert set(config.profiles) == set(registry.stages)
    assert set(config.prompts) == {key for key, stage in registry.stages.items() if stage.kind == "llm"}
    for key, stage in registry.stages.items():
        profile = config.profiles[key]
        if stage.kind != "llm":
            assert not profile.tools
        if stage.write_mode == "read_only":
            assert "write_file" not in profile.tools


def copied_config(tmp_path):
    import shutil

    for name in ("config", "prompts"):
        shutil.copytree(ROOT / name, tmp_path / name)
    return tmp_path


def test_digest_changes_and_is_location_independent(tmp_path):
    first = copied_config(tmp_path / "one")
    second = copied_config(tmp_path / "two")
    registry = load_registry(ROOT)
    baseline = load_context_config(first, registry, {}).digest
    assert baseline == load_context_config(second, registry, {}).digest
    for name in ("config/permissions.yaml", "config/skills.yaml"):
        path = second / name
        original = path.read_text()
        path.write_text(
            original.replace("declared_inputs", "task_scope", 1)
            if "permissions" in name
            else original.replace("Use when designing", "Use for designing", 1)
        )
        assert baseline != load_context_config(second, registry, {}).digest
        path.write_text(original)
    prompt = next((second / "prompts/stages").glob("*.md"))
    prompt.write_text(prompt.read_text() + "x")
    assert baseline != load_context_config(second, registry, {}).digest


def test_knowledge_stages_are_checked_and_leave_the_digest_alone(tmp_path):
    import pytest

    from aegisflow.context.config import ConfigError

    root = copied_config(tmp_path / "root")
    registry = load_registry(ROOT)
    path = root / "config/knowledge.yaml"
    shipped = load_context_config(root, registry, {})
    assert set(shipped.knowledge) < {key for key, stage in registry.stages.items() if stage.kind == "llm"}
    path.write_text("stages: {plan: {max_tokens: 7}}\n")
    changed = load_context_config(root, registry, {})
    assert {key: stage.max_tokens for key, stage in changed.knowledge.items()} == {"plan": 7}
    assert changed.digest == shipped.digest
    gate = next(key for key, stage in registry.stages.items() if stage.kind == "gate")
    for stage_id, limit, code in ((gate, 7, "unknown_stage"), ("nope", 7, "unknown_stage"), ("plan", 0, "")):
        path.write_text(f"stages: {{{stage_id}: {{max_tokens: {limit}}}}}\n")
        with pytest.raises(ConfigError, match=code or "invalid_contract"):
            load_context_config(root, registry, {})


def test_skill_digest_checks_auxiliary_file_and_missing_root(tmp_path):
    import pytest
    import yaml

    from aegisflow.context.config import ConfigError, skill_digest

    root = copied_config(tmp_path / "config-root")
    source = tmp_path / "skills" / "example"
    source.mkdir(parents=True)
    (source / "SKILL.md").write_text("one")
    (source / "helper.txt").write_text("two")
    path = root / "config/skills.yaml"
    data = yaml.safe_load(path.read_text())
    data["skills"] = data["skills"][:1]
    data["skills"][0]["source"] = {"root": "example", "path": "example"}
    data["skills"][0]["sha256"] = skill_digest(source)
    path.write_text(yaml.safe_dump(data))
    registry = load_registry(ROOT)
    assert load_context_config(root, registry, {}).skills[0].reason == "root_missing"
    assert load_context_config(root, registry, {"example": source.parent}).skills[0].available
    (source / "helper.txt").write_text("changed")
    with pytest.raises(ConfigError, match="skill_changed"):
        load_context_config(root, registry, {"example": source.parent})


def test_yaml_references_duplicates_and_extra_fields_are_rejected(tmp_path):
    import pytest

    from aegisflow.context.config import ConfigError

    root = copied_config(tmp_path / "root")
    path = root / "config/scripts.yaml"
    for content, code in (
        ("scripts: &x {}\n", "yaml_reference"),
        ("scripts: {}\nscripts: {}\n", "duplicate_key"),
        ("scripts: {}\nextra: 1\n", "invalid_contract"),
    ):
        path.write_text(content)
        with pytest.raises(ConfigError) as error:
            load_context_config(root, load_registry(ROOT), {})
        assert error.value.code == code


def test_configuration_errors(tmp_path):
    import copy

    import pytest
    import yaml

    from aegisflow.context.config import ConfigError

    root = copied_config(tmp_path / "root")
    registry = load_registry(ROOT)
    permission_path = root / "config/permissions.yaml"
    skill_path = root / "config/skills.yaml"
    permissions = yaml.safe_load(permission_path.read_text())
    skills = yaml.safe_load(skill_path.read_text())
    stage = next(
        key
        for key, value in registry.stages.items()
        if value.kind == "llm" and value.write_mode == "read_only"
    )
    gate = next(key for key, value in registry.stages.items() if value.kind == "gate")
    cases = []
    data = copy.deepcopy(permissions)
    del data["stages"][stage]
    cases.append((permission_path, data, "missing_profile"))
    data = copy.deepcopy(permissions)
    data["stages"]["unknown"] = "none"
    cases.append((permission_path, data, "unknown_stage"))
    data = copy.deepcopy(permissions)
    data["stages"][stage] = "unknown"
    cases.append((permission_path, data, "unknown_profile"))
    data = copy.deepcopy(permissions)
    data["stages"][gate] = "read"
    cases.append((permission_path, data, "stage_tools"))
    data = copy.deepcopy(permissions)
    data["stages"][stage] = "edit"
    cases.append((permission_path, data, "write_tool"))
    data = copy.deepcopy(permissions)
    data["profiles"]["read"]["write"] = "output_only"
    cases.append((permission_path, data, "profile_too_wide"))
    data = copy.deepcopy(skills)
    data["skills"].append(copy.deepcopy(data["skills"][0]))
    cases.append((skill_path, data, "duplicate_skill"))
    data = copy.deepcopy(skills)
    data["skills"][0]["requires"] = ["unknown"]
    cases.append((skill_path, data, "unknown_skill"))
    data = copy.deepcopy(skills)
    data["skills"][0]["requires"] = [data["skills"][0]["id"]]
    cases.append((skill_path, data, "skill_cycle"))
    for path, data, code in cases:
        original = path.read_text()
        path.write_text(yaml.safe_dump(data))
        with pytest.raises(ConfigError) as error:
            load_context_config(root, registry, {})
        assert error.value.code == code
        path.write_text(original)


def test_missing_skill_directory_and_script_schema(tmp_path):
    import pytest
    import yaml

    from aegisflow.context.config import ConfigError

    root = copied_config(tmp_path / "root")
    registry = load_registry(ROOT)
    missing_root = tmp_path / "missing-skills"
    missing_root.mkdir()
    with pytest.raises(ConfigError) as error:
        load_context_config(root, registry, {"builtin": missing_root})
    assert error.value.code == "skill_missing"
    scripts = root / "config/scripts.yaml"
    scripts.write_text(
        yaml.safe_dump(
            {
                "scripts": {
                    "demo": {
                        "id": "demo",
                        "argv": ["tool"],
                        "args": {"arg": {"type": "bad", "required": True}},
                        "profile": "read",
                    }
                }
            }
        )
    )
    with pytest.raises(ConfigError) as error:
        load_context_config(root, registry, {})
    assert error.value.code == "invalid_contract"


def test_skill_digest_refuses_symlink_and_large_directory(tmp_path):
    import pytest

    from aegisflow.context.config import ConfigError, skill_digest

    source = tmp_path / "skill"
    source.mkdir()
    target = source / "file"
    target.write_bytes(b"x" * (5 * 1024 * 1024 + 1))
    with pytest.raises(ConfigError) as error:
        skill_digest(source)
    assert error.value.code == "skill_too_large"
    target.unlink()
    (source / "link").symlink_to(tmp_path)
    with pytest.raises(ConfigError) as error:
        skill_digest(source)
    assert error.value.code == "skill_symlink"


def test_prompt_set_and_script_digest(tmp_path):
    import pytest
    import yaml

    from aegisflow.context.config import ConfigError

    root = copied_config(tmp_path / "root")
    registry = load_registry(ROOT)
    prompt = next((root / "prompts/stages").glob("*.md"))
    saved = prompt.read_bytes()
    prompt.unlink()
    with pytest.raises(ConfigError) as error:
        load_context_config(root, registry, {})
    assert error.value.code == "prompt_set"
    prompt.write_bytes(saved)
    (root / "tool").write_text("content")
    scripts = root / "config/scripts.yaml"
    scripts.write_text(
        yaml.safe_dump(
            {
                "scripts": {
                    "demo": {
                        "id": "demo",
                        "argv": ["tool"],
                        "sha256": "0" * 64,
                        "args": {},
                        "profile": "read",
                    }
                }
            }
        )
    )
    with pytest.raises(ConfigError) as error:
        load_context_config(root, registry, {})
    assert error.value.code == "script_changed"


def test_llm_cli_defaults():
    registry = load_registry(ROOT)
    for stage in registry.stages.values():
        if stage.kind == "llm":
            assert stage.cli is not None
            assert stage.cli.default == "claude"
            assert "fallback" not in stage.cli.model_dump()


def test_llm_permissions_allow_commands_only_for_llm():
    registry = load_registry(ROOT)
    config = load_context_config(ROOT, registry, {})
    for key, stage in registry.stages.items():
        profile = config.profiles[key]
        assert ("run_command" in profile.tools) == (stage.kind == "llm")
        if stage.kind == "llm":
            assert profile.commands == "sandbox_free"


def test_prompts_cover_workflow_outputs_and_are_distinct():
    from itertools import combinations

    from aegisflow.execution.stage_context import _intake_facts_instruction
    from aegisflow.orchestration.registry import workflow_outputs

    registry = load_registry(ROOT)
    config = load_context_config(ROOT, registry, {})
    for key, prompt in config.prompts.items():
        assert "submit_output" in prompt
        assert "digest" not in prompt.lower()
        assert "sha256" not in prompt.lower()
        assert 25 <= len(prompt.splitlines()) <= 45
        for workflow in registry.workflows.values():
            outputs = workflow_outputs(registry.stages[key], workflow.name)
            effective_prompt = prompt + _intake_facts_instruction(frozenset(item.name for item in outputs))
            for output in outputs:
                if output.owner == "llm" and output.name not in {"diff", "patch"}:
                    assert output.name in effective_prompt
    for first, second in combinations(config.prompts.values(), 2):
        assert (
            len(
                {line for line in first.splitlines() if line.strip()}
                & {line for line in second.splitlines() if line.strip()}
            )
            <= 5
        )


def test_skill_summaries_are_descriptive():
    config = load_context_config(ROOT, load_registry(ROOT), {})
    for skill in config.skills:
        assert skill.summary.rstrip(".").lower() != skill.id.replace("-", " ").lower()


def test_invalid_script_path_is_rejected(tmp_path):
    import pytest
    import yaml

    from aegisflow.context.config import ConfigError

    root = copied_config(tmp_path / "root")
    scripts = {
        "scripts": {
            "demo": {"id": "demo", "argv": ["../outside"], "sha256": "0" * 64, "args": {}, "profile": "read"}
        }
    }
    (root / "config/scripts.yaml").write_text(yaml.safe_dump(scripts))
    with pytest.raises(ConfigError) as error:
        load_context_config(root, load_registry(ROOT), {})
    assert error.value.code == "invalid_path"


def test_unknown_skill_stage_is_rejected(tmp_path):
    import pytest
    import yaml

    from aegisflow.context.config import ConfigError

    root = copied_config(tmp_path / "root")
    path = root / "config/skills.yaml"
    data = yaml.safe_load(path.read_text())
    data["skills"][0]["stages"] = ["unknown"]
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(ConfigError) as error:
        load_context_config(root, load_registry(ROOT), {})
    assert error.value.code == "unknown_stage"
    assert error.value.path == "config/skills.yaml"


def test_invalid_prompt_encoding_is_rejected(tmp_path):
    import pytest

    from aegisflow.context.config import ConfigError

    root = copied_config(tmp_path / "root")
    prompt = next((root / "prompts/stages").glob("*.md"))
    prompt.write_bytes(bytes([255]))
    with pytest.raises(ConfigError) as error:
        load_context_config(root, load_registry(ROOT), {})
    assert error.value.code == "invalid_prompt"


def test_missing_config_file_is_rejected(tmp_path):
    import pytest

    from aegisflow.context.config import ConfigError

    root = copied_config(tmp_path / "root")
    (root / "config/scripts.yaml").unlink()
    with pytest.raises(ConfigError) as error:
        load_context_config(root, load_registry(ROOT), {})
    assert error.value.code == "missing_file"


def test_unreadable_config_file_is_rejected(tmp_path):
    import pytest

    from aegisflow.context.config import ConfigError

    root = copied_config(tmp_path / "root")
    path = root / "config/scripts.yaml"
    path.unlink()
    path.mkdir()
    with pytest.raises(ConfigError) as error:
        load_context_config(root, load_registry(ROOT), {})
    assert error.value.code == "unreadable_file"


def test_invalid_yaml_is_rejected(tmp_path):
    import pytest

    from aegisflow.context.config import ConfigError

    root = copied_config(tmp_path / "root")
    (root / "config/scripts.yaml").write_text("scripts: [\n")
    with pytest.raises(ConfigError) as error:
        load_context_config(root, load_registry(ROOT), {})
    assert error.value.code == "invalid_yaml"


def test_invalid_yaml_document_is_rejected(tmp_path):
    import pytest

    from aegisflow.context.config import ConfigError

    root = copied_config(tmp_path / "root")
    (root / "config/scripts.yaml").write_text("[]\n")
    with pytest.raises(ConfigError) as error:
        load_context_config(root, load_registry(ROOT), {})
    assert error.value.code == "invalid_document"


def test_ui_digest_is_canonical_and_covers_all_repositories(tmp_path):
    import shutil

    import yaml

    root = copied_config(tmp_path / "root")
    ui = root / "config/ui"
    shutil.rmtree(ui, ignore_errors=True)
    registry = load_registry(ROOT)
    baseline = load_context_config(root, registry, {}).digest
    ui.mkdir()
    (ui / "README.md").write_text("ignored")
    (ui / "example.yml").write_text("ignored")
    assert load_context_config(root, registry, {}).digest == baseline
    data = {
        "build": ["build"],
        "start": ["start"],
        "port": 3000,
        "ready_path": "/",
        "locale": "en-US",
        "theme": "light",
        "timezone": "UTC",
        "now": "2026-12-24T00:00:00+00:00",
        "states": {"ready": {"ready": {"label": "App"}}},
    }
    first = ui / "repo-one.yaml"
    first.write_text(yaml.safe_dump(data))
    one = load_context_config(root, registry, {}).digest
    assert one != baseline
    first.write_text("# comment\n" + yaml.safe_dump(data, sort_keys=False))
    assert load_context_config(root, registry, {}).digest == one
    second = ui / "repo-two.yaml"
    second.write_text(yaml.safe_dump(data))
    two = load_context_config(root, registry, {}).digest
    assert two != one
    data["port"] = 3001
    second.write_text(yaml.safe_dump(data))
    assert load_context_config(root, registry, {}).digest != two


def test_ui_digest_rejects_invalid_yaml_and_symlink(tmp_path):
    import pytest

    from aegisflow.context.config import ConfigError

    root = copied_config(tmp_path / "root")
    ui = root / "config/ui"
    ui.mkdir(parents=True, exist_ok=True)
    path = ui / "bad.yaml"
    registry = load_registry(ROOT)
    path.write_text("invalid: [\n")
    with pytest.raises(ConfigError) as error:
        load_context_config(root, registry, {})
    assert error.value.path == "config/ui/bad.yaml"
    path.unlink()
    path.symlink_to(ui / "missing.yaml")
    with pytest.raises(ConfigError) as error:
        load_context_config(root, registry, {})
    assert error.value.path == "config/ui/bad.yaml"
