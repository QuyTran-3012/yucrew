from aegisflow.skills_import.kinds import Repository, candidates
from aegisflow.skills_import.unpack import SourceFile


def source() -> Repository:
    return Repository(owner="example", repo="tools", commit="a" * 40, stars=42, license="MIT")


def files(**items: str) -> tuple[SourceFile, ...]:
    return tuple(
        SourceFile(path=path.replace("__", "/"), data=value.encode()) for path, value in items.items()
    )


def test_skill_and_broken_front_matter() -> None:
    found = candidates(files(skills__one__SKILL_md="---\nname: One\ndescription: hello\n---\nbody"), source())
    # Tên tệp có dấu chấm được cung cấp trực tiếp.
    assert found == ()
    found = candidates(
        (SourceFile(path="skills/one/SKILL.md", data=b"---\nname: One\ndescription: hello\n---\nbody"),),
        source(),
    )
    assert len(found) == 1
    assert (found[0].candidate.kind, found[0].candidate.name, found[0].candidate.summary) == (
        "skill",
        "One",
        "hello",
    )
    assert found[0].candidate.source.path == "skills/one"
    assert found[0].candidate.source.commit == "a" * 40
    assert found[0].candidate.model_dump(by_alias=True)["updatedAt"] is None
    assert found[0].candidate.license == "MIT"
    assert found[0].candidate.bytes == len(found[0].files[0].data)
    broken = candidates((SourceFile(path="bad/SKILL.md", data=b"---\nname: [broken\n---\n"),), source())
    assert broken[0].candidate.name == "bad"
    assert broken[0].candidate.summary == ""


def test_seven_skills_prioritize_link_and_allow_ten_attempts() -> None:
    data = tuple(SourceFile(path=f"skills/s{i}/SKILL.md", data=b"body") for i in range(7))
    found = candidates(data, source(), preferred_path="skills/s6")
    assert len(found) == 7
    assert found[0].candidate.source.path == "skills/s6"
    assert len({item.candidate.id for item in found}) == 7


def test_plugin_parts_and_mcp() -> None:
    data = (
        SourceFile(path=".claude-plugin/plugin.json", data=b'{"name":"plugin"}'),
        SourceFile(path="skills/demo/SKILL.md", data=b"body"),
        SourceFile(path="hooks/hooks.json", data=b"{}"),
        SourceFile(path=".mcp.json", data=b'{"mcpServers":{"server":{}}}'),
        SourceFile(path="commands/check.md", data=b"check"),
    )
    plugin = candidates(data, source())[0]
    assert plugin.candidate.kind == "plugin"
    assert {(part.kind, part.name, part.used) for part in plugin.parts} == {
        ("skill", "demo", True),
        ("hook", "hooks", False),
        ("mcp", "server", False),
        ("command", "check", False),
    }
    mcp = candidates(
        (
            SourceFile(
                path="server/package.json",
                data=b'{"name":"server","dependencies":{"@modelcontextprotocol/sdk":"1"}}',
            ),
        ),
        source(),
    )
    assert len(mcp) == 1
    assert (mcp[0].candidate.kind, mcp[0].candidate.source.path) == ("mcp", "server")


def test_fallback_name_is_plain_text():
    files = (SourceFile(path="**demo**/SKILL.md", data=b"hello"),)
    result = candidates(files, Repository(owner="team", repo="repo", commit="a" * 40))
    assert result[0].candidate.name == "demo"
