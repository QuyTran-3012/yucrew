import pytest

from aegisflow.runtime.workspace import collect_diff
from tests.context.conftest import repo as repo


def test_temporary_directory_removed_after_error(tmp_path, monkeypatch):
    from unittest.mock import create_autospec

    from aegisflow.runtime import workspace
    from aegisflow.runtime.docker import Docker
    from aegisflow.runtime.sandbox import Snapshot

    seen = []

    def fail(docker, snapshot, target, **kwargs):
        seen.append(target)
        raise ValueError("failure")

    monkeypatch.setattr(workspace, "export_tree", fail)
    with pytest.raises(ValueError, match="failure"):
        collect_diff(create_autospec(Docker), create_autospec(Snapshot), tmp_path, allowed_files=())
    assert len(seen) == 1 and not seen[0].exists()


def test_real_workspace_round_trip(repo, tmp_path, docker, image):
    from uuid import uuid4

    from aegisflow.context.source_tree import SourceTree
    from aegisflow.runtime.sandbox import Grant, Limits, Sandbox, build_spec
    from aegisflow.runtime.workspace import prepare_workspace

    root, git, commit = repo
    sha = commit({"edit": b"old", "delete": b"old", "mode": b"run"})
    base = tmp_path / "base"
    base.mkdir()
    grant = Grant(
        install_id=docker.install_id,
        attempt_id=uuid4().hex,
        request_id=uuid4().hex,
        generation=1,
        policy_epoch=1,
        writable=True,
    )
    snapshot, report = prepare_workspace(docker, grant, SourceTree(root, sha), base)
    assert report.files == 3
    sandbox = Sandbox.start(docker, build_spec(grant, snapshot, Limits(), image=image))
    try:
        result = sandbox.run(
            (
                "sh",
                "-c",
                "printf changed > edit; rm delete; chmod +x mode; "
                "mkdir -p new node_modules; printf new > new/file; printf ignore > node_modules/x",
            ),
            20,
        )
        assert result.exit_code == 0
        diff = collect_diff(docker, snapshot, base, allowed_files=("**",))
        assert diff.changed_files == ("delete", "edit", "mode", "new/file")
        assert diff.patch
    finally:
        sandbox.close()


def test_workspace_imports_work_tree_and_compares_against_start(repo, tmp_path, monkeypatch):
    from unittest.mock import create_autospec

    from aegisflow.context.source_tree import SourceTree
    from aegisflow.runtime import workspace
    from aegisflow.runtime.diff import compute_diff
    from aegisflow.runtime.docker import Docker
    from aegisflow.runtime.sandbox import Grant

    root, _, commit = repo
    start = commit({"dependency.txt": b"dependency\n", "task.txt": b"old\n"})
    work = commit({"task.txt": b"changed\n"})
    base = tmp_path / "base"
    base.mkdir()
    captured = tmp_path / "captured"
    seen = []

    def fake_import(docker, source, grant):
        import shutil

        seen.append(source)
        shutil.copytree(source, captured)
        return "snapshot"

    monkeypatch.setattr(workspace, "import_tree", fake_import)
    snapshot, _ = workspace.prepare_workspace(
        create_autospec(Docker),
        create_autospec(Grant),
        SourceTree(root, start),
        base,
        work=SourceTree(root, work),
    )
    assert snapshot == "snapshot"
    assert not seen[0].exists()
    assert (captured / "dependency.txt").read_bytes() == b"dependency\n"
    diff = compute_diff(base, captured, allowed_files=("**",))
    assert diff.changed_files == ("task.txt",)
    assert b"changed" in diff.patch
    (captured / "task.txt").write_bytes(b"old\n")
    assert not compute_diff(base, captured, allowed_files=("**",)).patch


def test_workspace_keeps_committed_link_and_ignores_environment_links(repo, tmp_path, docker, image):
    import os
    from uuid import uuid4

    from aegisflow.context.source_tree import SourceTree
    from aegisflow.runtime.diff import DiffRejected
    from aegisflow.runtime.sandbox import Grant, Limits, Sandbox, build_spec
    from aegisflow.runtime.workspace import prepare_workspace

    root, git, commit = repo
    commit({"code": b"old"})
    (root / "link").symlink_to("code")
    git("add", "link")
    git("commit", "-qm", "link")
    base = tmp_path / "base"
    base.mkdir()
    grant = Grant(
        install_id=docker.install_id,
        attempt_id=uuid4().hex,
        request_id=uuid4().hex,
        generation=1,
        policy_epoch=1,
        writable=True,
    )
    snapshot, _ = prepare_workspace(docker, grant, SourceTree(root, git("rev-parse", "HEAD")), base)
    assert os.readlink(base / "link") == "code"
    sandbox = Sandbox.start(docker, build_spec(grant, snapshot, Limits(), image=image))
    try:
        assert (
            sandbox.run(
                ("sh", "-c", "printf changed > code; mkdir .venv; ln -s /outside .venv/python"), 20
            ).exit_code
            == 0
        )
        result = collect_diff(docker, snapshot, base, allowed_files=("code",))
        assert result.changed_files == ("code",)
        assert result.omitted_files == 1
        assert b"changed" in result.patch
        assert sandbox.run(("sh", "-c", "rm link; printf replacement > link"), 20).exit_code == 0
        with pytest.raises(DiffRejected, match="symlink") as caught:
            collect_diff(docker, snapshot, base, allowed_files=("**",))
        assert caught.value.path == "link"
    finally:
        sandbox.close()


def test_skipped_committed_links_survive_workspace_diff_without_deletions(repo, tmp_path, docker, image):
    import os
    from uuid import uuid4

    from aegisflow.context.source_tree import SourceTree
    from aegisflow.runtime.diff import DiffRejected
    from aegisflow.runtime.sandbox import Grant, Limits, Sandbox, build_spec
    from aegisflow.runtime.tree import copy_snapshot
    from aegisflow.runtime.workspace import prepare_workspace

    root, git, commit = repo
    commit({"code": b"old", ".gitignore": b"ignored-link\n"})
    targets = {
        "absolute": "/outside",
        "escape": "../outside",
        "loop": "loop",
        "through": "absolute",
        "ignored-link": "/outside",
        "safe": "code",
    }
    for name, target in targets.items():
        (root / name).symlink_to(target)
    os.symlink(bytes([255]), os.fsencode(root / "invalid-target"))
    git("add", "-f", *targets, "invalid-target")
    git("commit", "-qm", "links")
    base = tmp_path / "base"
    base.mkdir()
    grant = Grant(
        install_id=docker.install_id,
        attempt_id=uuid4().hex,
        request_id=uuid4().hex,
        generation=1,
        policy_epoch=1,
        writable=True,
    )
    snapshot, report = prepare_workspace(docker, grant, SourceTree(root, git("rev-parse", "HEAD")), base)
    skipped = set(targets) - {"safe"} | {"invalid-target"}
    assert set(report.skipped) == {(name, "symlink") for name in skipped}
    assert all(not os.path.lexists(base / name) for name in skipped)
    assert os.readlink(base / "safe") == "code"
    snapshot = copy_snapshot(docker, snapshot, grant)
    assert not collect_diff(docker, snapshot, base, allowed_files=("**",)).patch
    sandbox = Sandbox.start(docker, build_spec(grant, snapshot, Limits(), image=image))
    try:
        assert sandbox.write_file("/workspace/code", "paid work").exit_code == 0
        result = collect_diff(docker, snapshot, base, allowed_files=("code",))
        assert result.changed_files == ("code",)
        assert b"paid work" in result.patch
        for name, command in (
            ("absolute", "printf replacement > absolute"),
            ("ignored-link", "ln -s code ignored-link"),
            ("escape", "mkdir escape; printf replacement > escape/child"),
        ):
            assert sandbox.run(("sh", "-c", command), 20).exit_code == 0
            with pytest.raises(DiffRejected, match="symlink") as caught:
                collect_diff(docker, snapshot, base, allowed_files=("**",))
            assert caught.value.path == name
            assert sandbox.run(("rm", "-rf", name), 20).exit_code == 0
    finally:
        sandbox.close()
