from pathlib import Path
from typing import Literal

import pytest

from aegisflow.orchestration.registry import load_registry
from aegisflow.orchestration.route_rules import cli_order, independence, load_rules, tier_for

ROOT = Path(__file__).resolve().parents[3]


def test_orders_tiers_and_consistency():
    registry = load_registry(ROOT)
    rules = load_rules(ROOT, registry.stages)
    for stage in registry.stages.values():
        if stage.kind != "llm":
            continue
        assert cli_order(rules, stage.role) == (
            ("codex", "claude") if stage.role == "developer" else ("claude", "codex")
        )
        if stage.role != "developer":
            assert tier_for(rules, stage, None, False) == stage.model_tier
    stage = next(stage for stage in registry.stages.values() if stage.role == "developer")
    cases: tuple[tuple[Literal["low", "med", "high"] | None, str], ...] = (
        ("low", "cheap"),
        ("med", "cheap"),
        ("high", "strong"),
        (None, "strong"),
    )
    for risk, expected in cases:
        assert tier_for(rules, stage, risk, False) == expected
        assert tier_for(rules, stage, risk, True) == "strong"
    assert independence("claude", "claude") == "same"
    assert independence("codex", "claude") == "different"


def test_invalid_rule_document(tmp_path):
    registry = load_registry(ROOT)
    (tmp_path / "workflows").mkdir()
    (tmp_path / "workflows/routes.yaml").write_text("roles: {}\n")
    with pytest.raises(ValueError):
        load_rules(tmp_path, registry.stages)


def test_tampered_pin_is_refused():
    from types import SimpleNamespace

    from aegisflow.orchestration.route_rules import rules_for

    registry = load_registry(ROOT)
    rules = registry.route_rules
    assert rules is not None
    row = SimpleNamespace(route_rule_version="incorrect", route_rules=rules.model_dump(mode="json"))
    with pytest.raises(ValueError, match="route_rules_version_mismatch"):
        rules_for(row, rules)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("analyst: {cli: [claude, codex], tier: cheap}", "unknown: {cli: [claude, codex], tier: cheap}"),
        ("cli: [claude, codex]", "cli: []"),
        ("cli: [claude, codex]", "cli: [claude, claude]"),
        ("cli: [claude, codex]", "cli: [other]"),
        ("tier: cheap", "tier: unknown"),
    ],
)
def test_invalid_role_rules(tmp_path, old, new):
    registry = load_registry(ROOT)
    folder = tmp_path / "workflows"
    folder.mkdir()
    content = (ROOT / "workflows/routes.yaml").read_text()
    (folder / "routes.yaml").write_text(content.replace(old, new, 1))
    with pytest.raises(ValueError):
        load_rules(tmp_path, registry.stages)
