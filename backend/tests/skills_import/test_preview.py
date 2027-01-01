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
    assert result.blocked == ()
    assert result.perStage[0].limit == 10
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


def test_preview_limit_cannot_be_overridden():
    import pytest
    from pydantic import ValidationError

    from aegisflow.skills_import.preview import StageCount

    with pytest.raises(ValidationError):
        StageCount(stage="example", projectId=None, now=0, after=0, limit=9)


def test_preview_and_run_agree():
    from aegisflow.context.skills import select_skills
    from aegisflow.contracts.artifacts import Stack
    from aegisflow.skills_import.preview import preview

    for count in range(15):
        config = ContextConfig(
            profiles={},
            skills=tuple(skill(f"s{i:02}") for i in range(count)),
            scripts={},
            prompts={},
            digest="a" * 64,
        )
        extra = skill("new")
        result = preview(config, extra, ("example",), ("p1",), kind="skill")
        extended = config.model_copy(update={"skills": (*config.skills, extra)})
        selected = select_skills(
            "example",
            extended,
            Stack(lang=(), framework=(), ui=(), db=(), test=(), signals=()),
            None,
            frozenset(),
            (),
            project_id="p1",
        )
        assert result.perStage[0].leftOut == tuple(s.id for s in selected.skipped if s.reason == "over_limit")
        assert "skill_limit" not in result.blocked
