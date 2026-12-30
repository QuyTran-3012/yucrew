from aegisflow.context.config import ContextConfig, Skill, SkillSource


def skill(name):
    return Skill(
        id=name,
        function=name,
        stages=("example",),
        when={},
        requires=(),
        source=SkillSource(root="builtin", path=name),
        sha256="a" * 64,
        summary=name,
        available=True,
    )


def test_preview_counts_seventh_skill_and_keeps_config():
    from aegisflow.skills_import.preview import preview

    config = ContextConfig(
        profiles={}, skills=tuple(skill(f"s{i}") for i in range(6)), scripts={}, prompts={}, digest="a" * 64
    )
    result = preview(config, skill("new"), ("example",), ("p1",), kind="skill")
    assert result.perStage[0].now == 6
    assert result.perStage[0].after == 7
    assert result.blocked == ("skill_limit",)
    assert len(config.skills) == 6


def test_preview_reports_blocking_conditions():
    from aegisflow.skills_import.preview import preview

    config = ContextConfig(profiles={}, skills=(skill("same"),), scripts={}, prompts={}, digest="a" * 64)
    result = preview(config, skill("same"), ("example",), ("p1",), kind="mcp", dangerous=True, stale=True)
    assert set(result.blocked) == {"same_name", "dangerous", "mcp_not_supported", "stale_revision"}


def test_preview_rejects_case_insensitive_duplicate_plugin_skills():
    from aegisflow.skills_import.preview import preview

    config = ContextConfig(profiles={}, skills=(), scripts={}, prompts={}, digest="a" * 64)
    result = preview(
        config, skill("Sample"), (), (), kind="plugin", extras=(skill("Sample"), skill("sample"))
    )
    assert "same_name" in result.blocked
