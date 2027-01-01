"""Bản clone sạch phải dùng được mọi skill của stage mà không cần cấu hình thêm."""

from pathlib import Path

import yaml

from aegisflow.context.agent_bundle import materialize
from aegisflow.context.agent_versions import installed_bundle
from aegisflow.context.config import load_context_config
from aegisflow.context.skills import select_skills
from aegisflow.contracts.artifacts import Stack
from aegisflow.evaluation.subject import PRODUCT_ROOT
from aegisflow.orchestration.registry import load_registry
from aegisflow.settings import Settings


def _settings(tmp_path: Path) -> Settings:
    return Settings.model_validate(dict(database_url="unused", data_dir=tmp_path))


def test_every_configured_skill_ships_with_the_product(tmp_path):
    roots = _settings(tmp_path).parsed_skill_roots()
    config = load_context_config(PRODUCT_ROOT, load_registry(PRODUCT_ROOT), roots)
    assert config.skills
    assert [skill.id for skill in config.skills if not skill.available] == []
    shipped = {path.name for path in (PRODUCT_ROOT / "skills/builtin").iterdir() if path.is_dir()}
    configured = {skill.source.path for skill in config.skills}
    unattached = yaml.safe_load((PRODUCT_ROOT / "skills/builtin/unattached.yaml").read_text())["skills"]
    extra = {item["path"] for item in unattached}
    assert configured.isdisjoint(extra)
    assert shipped == configured | extra


def test_a_clean_install_packs_and_reloads_its_agent_version(tmp_path):
    # Skill có chữ giống bí mật làm bước này hỏng, và worker không khởi động được.
    bundle = installed_bundle(PRODUCT_ROOT, _settings(tmp_path))
    loaded = materialize(bundle)
    assert loaded.version == bundle.version
    assert all(skill.available for skill in loaded.config.skills)


def test_design_stage_is_not_blocked_on_a_clean_install(tmp_path):
    config = load_context_config(
        PRODUCT_ROOT, load_registry(PRODUCT_ROOT), _settings(tmp_path).parsed_skill_roots()
    )
    stack = Stack.model_construct(signals=(), framework=(), ui=(), db=())
    chosen = select_skills("ui_design", config, stack, None, frozenset({"ui"}), ()).chosen
    assert [skill.id for skill in chosen] == ["frontend-design"]
