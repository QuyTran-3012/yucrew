import pytest

from aegisflow.context.config import ConfigError, skill_digest
from aegisflow.runtime.docker import Docker
from aegisflow.runtime.sandbox import Grant, Limits, Snapshot, build_spec


def test_skills_copy_is_verified_and_cleaned(tmp_path, monkeypatch):
    from aegisflow.runtime import skills

    source = tmp_path / "source"
    source.mkdir()
    (source / "SKILL.md").write_text("original")
    script = source / "run.sh"
    script.write_text("#!/bin/sh\nexit 0\n")
    script.chmod(0o700)
    digest = skill_digest(source)
    grant = Grant(
        install_id="i", attempt_id="a", request_id="r", generation=1, policy_epoch=1, writable=False
    )
    observed = []

    def imported(docker, directory, received_grant, *, image):
        observed.append(directory)
        assert image == "unused"
        assert (directory / "alpha" / "SKILL.md").read_text() == "original"
        assert (directory / "alpha/run.sh").stat().st_mode & 0o777 == 0o700
        assert received_grant == grant
        return Snapshot(volume="v", tree_digest="a" * 64)

    monkeypatch.setattr(skills, "import_tree", imported)
    result = skills.skills_volume(Docker("i"), grant, {"alpha": (source, digest)}, image="unused")
    assert result.volume == "v"
    assert not observed[0].exists()
    (source / "SKILL.md").write_text("changed")
    with pytest.raises(ConfigError, match="skill_changed"):
        skills.skills_volume(Docker("i"), grant, {"alpha": (source, digest)}, image="unused")
    assert len(observed) == 1


def test_skills_limit_and_symlink_refused(tmp_path):
    from aegisflow.runtime.skills import skills_volume

    grant = Grant(
        install_id="i", attempt_id="a", request_id="r", generation=1, policy_epoch=1, writable=False
    )
    source = tmp_path / "source"
    source.mkdir()
    (source / "link").symlink_to("missing")
    with pytest.raises(ConfigError):
        skills_volume(Docker("i"), grant, {"alpha": (source, "a" * 64)}, image="unused")
    with pytest.raises(ConfigError, match="skill_limit"):
        skills_volume(Docker("i"), grant, {str(i): (source, "a" * 64) for i in range(11)}, image="unused")


def test_skills_mount_is_read_only():
    grant = Grant(
        install_id="i", attempt_id="a", request_id="r", generation=1, policy_epoch=1, writable=False
    )
    snapshot = Snapshot(volume="workspace", tree_digest="a" * 64)
    skill = Snapshot(volume="skill", tree_digest="b" * 64)
    spec = build_spec(grant, snapshot, Limits(), image="sha256:" + "c" * 64, skills=skill)
    assert "type=volume,src=skill,dst=/skills,readonly" in spec.argv()
    assert spec.argv()[spec.argv().index("--user") + 1] == "10001:10001"


def test_real_sandbox_skills_are_read_only_and_excluded(docker, image, tmp_path):
    from aegisflow.runtime.sandbox import Sandbox
    from aegisflow.runtime.skills import skills_volume
    from aegisflow.runtime.tree import export_tree, import_tree

    source = tmp_path / "source"
    source.mkdir()
    (source / "SKILL.md").write_text("skill text")
    script = source / "run.sh"
    script.write_text("#!/bin/sh\nexit 0\n")
    script.chmod(0o700)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "file").write_text("workspace")
    grant = Grant(
        install_id=docker.install_id,
        attempt_id="attempt",
        request_id="request",
        generation=1,
        policy_epoch=1,
        writable=True,
    )
    snapshot = import_tree(docker, workspace, grant)
    skill = skills_volume(docker, grant, {"alpha": (source, skill_digest(source))}, image=image)
    box = Sandbox.start(docker, build_spec(grant, snapshot, Limits(), image=image, skills=skill))
    try:
        assert box.read_file("/skills/alpha/SKILL.md").stdout == "skill text"
        assert box.run(("/skills/alpha/run.sh",), 10).exit_code == 0
        assert box.run(("id", "-u"), 10).stdout.strip() == "10001"
        assert box.read_file("file").stdout == "workspace"
        assert box.read_file("./file").stdout == "workspace"
        assert box.write_file("./a//b.txt", "x").exit_code == 0
        assert box.read_file("/workspace/a/b.txt").stdout == "x"
        assert box.run(("rm", "-r", "/workspace/a"), 10).exit_code == 0
        assert box.run(("cat", "/skills/alpha/SKILL.md"), 10).stdout == "skill text"
        with pytest.raises(ValueError):
            box.write_file("/skills/alpha/SKILL.md", "bad")
        assert box.run(("sh", "-c", "echo bad > /skills/alpha/SKILL.md"), 10).exit_code != 0
        for path in ("/skills", "/skills/../workspace/file", "../etc/passwd", "/etc/passwd", ""):
            with pytest.raises(ValueError):
                box.read_file(path)
        assert box.run(("ln", "-s", "/skills/alpha/SKILL.md", "/workspace/link"), 10).exit_code == 0
        assert box.read_file("/workspace/link").exit_code != 0
        assert box.run(("rm", "/workspace/link"), 10).exit_code == 0
        target = tmp_path / "export"
        target.mkdir()
        export_tree(docker, snapshot, target, max_bytes=1000, max_files=10)
        assert {p.name for p in target.iterdir()} == {"file"}
    finally:
        box.close()


def test_protected_skill_file_is_refused(tmp_path):
    from aegisflow.runtime.skills import skills_volume

    source = tmp_path / "source"
    source.mkdir()
    (source / ("." + "env")).write_text("x")
    grant = Grant(
        install_id="i", attempt_id="a", request_id="r", generation=1, policy_epoch=1, writable=False
    )
    with pytest.raises(ConfigError, match="skill_protected"):
        skills_volume(Docker("i"), grant, {"alpha": (source, skill_digest(source))}, image="unused")
