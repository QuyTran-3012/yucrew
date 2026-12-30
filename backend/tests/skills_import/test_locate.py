from aegisflow.skills_import.locate import locate


def test_find_and_prioritize_skill_folders():
    names = tuple(f"repo/other/{i}" for i in range(5000)) + (
        "repo/skills/a/SKILL.md",
        "repo/skills/b/SKILL.md",
        "repo/skills/c/SKILL.md",
        "repo/skills/d/SKILL.md",
        "repo/skills/e/SKILL.md",
        "repo/skills/f/SKILL.md",
    )
    assert locate(names, "skills/c") == ("skills/c", "skills/a", "skills/b", "skills/d", "skills/e")
    assert locate(names, "b", skill_name=True) == ("skills/b",)
    assert locate(names, "missing", skill_name=True) == ()
