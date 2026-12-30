import hashlib
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from aegisflow.delivery.candidate import Checkpoint, DeliveryRejected, assemble, verify_candidate
from aegisflow.delivery.git import GitFailed, apply_patch, commit_tree, keep, run_git
from aegisflow.delivery.scope import TaskGrant, compare_trees
from aegisflow.runtime.diff import compute_diff


def git(repo: Path, *args: str, data: bytes | None = None) -> bytes:
    env = {
        "PATH": os.environ["PATH"],
        "HOME": "/nonexistent",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "LC_ALL": "C",
    }
    return subprocess.run(
        [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "core.attributesFile=/dev/null",
            "-c",
            "core.fsmonitor=false",
            *args,
        ],
        cwd=repo,
        env=env,
        input=data,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=30,
    ).stdout


@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, str, Path, Path]:
    work = tmp_path / "work"
    work.mkdir()
    git(work, "init", "-q")
    git(work, "config", "user.name", "Test")
    git(work, "config", "user.email", "test@localhost")
    (work / "old").write_text("old\n")
    git(work, "add", "--", "old")
    git(work, "commit", "-qm", "base")
    base = git(work, "rev-parse", "HEAD").decode().strip()
    bare = tmp_path / "bare.git"
    git(tmp_path, "clone", "-q", "--bare", str(work), str(bare))
    before = tmp_path / "before"
    after = tmp_path / "after"
    before.mkdir()
    after.mkdir()
    (before / "old").write_text("old\n")
    (after / "old").write_text("old\n")
    return bare, base, before, after


def checkpoint(
    key: str, patch: bytes, base: str, result: str, allowed: tuple[str, ...], deps: tuple[str, ...] = ()
) -> Checkpoint:
    return Checkpoint(
        task_key=key,
        depends_on=deps,
        allowed_files=allowed,
        patch=patch,
        patch_sha256=hashlib.sha256(patch).hexdigest(),
    )


def test_round_trip_and_deterministic_commit(repo: tuple[Path, str, Path, Path]) -> None:
    bare, base, before, after = repo
    (after / "old").unlink()
    (after / "tên file").write_bytes(b"\x00\xffbinary")
    (after / "empty").touch()
    (after / "run").write_text("run\n")
    (after / "run").chmod(0o755)
    patch = compute_diff(before, after, allowed_files=("**",)).patch
    tree = apply_patch(bare, base, patch)
    date = datetime(2026, 1, 1, tzinfo=UTC)
    first = commit_tree(bare, tree, base, message="test", at=date)
    assert first == commit_tree(bare, tree, base, message="test", at=date)
    report = compare_trees(bare, base, tree, (TaskGrant(key="a", allowed_files=("**",)),))
    assert {c.path for c in report.changes} == {"old", "tên file", "empty", "run"}
    assert not report.outside and not report.forbidden
    keep(bare, "refs/aegisflow/request/1", first)
    assert run_git(bare, "rev-parse", "refs/aegisflow/request/1").strip().decode() == first
    with pytest.raises(GitFailed):
        keep(bare, "refs/heads/main", first)


def test_conflict_leaves_no_ref(repo: tuple[Path, str, Path, Path]) -> None:
    bare, base, before, after = repo
    (after / "old").write_text("new\n")
    patch = compute_diff(before, after, allowed_files=("**",)).patch
    tree = apply_patch(bare, base, patch)
    with pytest.raises(GitFailed) as exc:
        apply_patch(bare, tree, patch)
    assert exc.value.code == "patch_conflict"
    assert run_git(bare, "for-each-ref", "--format=%(refname)", "refs/aegisflow/") == b""


def test_scope_per_task_and_dependencies(repo: tuple[Path, str, Path, Path]) -> None:
    bare, base, before, after = repo
    (after / "a").write_text("a")
    p1 = compute_diff(before, after, allowed_files=("**",)).patch
    tree1 = apply_patch(bare, base, p1)
    (before / "a").write_text("a")
    (after / "a").write_text("changed")
    p2 = compute_diff(before, after, allowed_files=("**",)).patch
    tree2 = apply_patch(bare, tree1, p2)
    c1 = checkpoint("a", p1, base, tree1, ("a",))
    c2 = checkpoint("b", p2, tree1, tree2, ("b",), ("a",))
    with pytest.raises(DeliveryRejected) as exc:
        assemble(bare, base, (c2, c1), ("a", "b"), message="x", at=datetime(2026, 1, 1, tzinfo=UTC))
    assert exc.value.code == "scope_violation"
    c2 = checkpoint("b", p2, tree1, tree2, ("a",), ("a",))
    candidate = assemble(bare, base, (c2, c1), ("a", "b"), message="x", at=datetime(2026, 1, 1, tzinfo=UTC))
    assert candidate.order == ("a", "b")
    verify_candidate(bare, candidate, tree2)
    with pytest.raises(DeliveryRejected, match="tree_mismatch"):
        verify_candidate(bare, candidate, tree1)
    with pytest.raises(DeliveryRejected, match="checkpoint_missing"):
        assemble(bare, base, (c1,), ("a", "b"), message="x", at=datetime(2026, 1, 1, tzinfo=UTC))


def test_forbidden_modes_and_renames(repo: tuple[Path, str, Path, Path]) -> None:
    bare, base, _, _ = repo
    index = bare.parent / "index"
    run_git(bare, "read-tree", base, index=index)
    blob = run_git(bare, "hash-object", "-w", "--stdin", input=b"content").strip().decode()
    run_git(bare, "update-index", "--index-info", input=b"0 " + b"0" * 40 + b"\told\n", index=index)
    for mode, name, oid in [
        ("100644", "renamed", blob),
        ("120000", "link", blob),
        ("160000", "module", base),
        ("100644", ".env", blob),
        ("100644", "bad\nname", blob),
    ]:
        run_git(bare, "update-index", "--add", "--cacheinfo", mode, oid, name, index=index)
    tree = run_git(bare, "write-tree", index=index).strip().decode()
    report = compare_trees(bare, base, tree, (TaskGrant(key="a", allowed_files=("renamed",)),))
    assert {c.path for c in report.changes} == {"old", "renamed", "link", "module", ".env", "bad\nname"}
    assert {c.kind for c in report.changes if c.path in ("old", "renamed")} == {"added", "deleted"}
    assert set(report.forbidden) == {"link", "module", ".env", "bad\nname"}
    assert "old" in report.outside


def test_invalid_dependencies_digest_and_empty(repo: tuple[Path, str, Path, Path]) -> None:
    bare, base, _, _ = repo
    now = datetime(2026, 1, 1, tzinfo=UTC)
    empty = checkpoint("a", b"", base, base, ("**",))
    with pytest.raises(DeliveryRejected, match="empty_candidate"):
        assemble(bare, base, (empty,), ("a",), message="x", at=now)
    invalid = checkpoint("a", b"", base, base, ("**",), ("missing",))
    with pytest.raises(DeliveryRejected, match="dependency_invalid"):
        assemble(bare, base, (invalid,), ("a",), message="x", at=now)
    invalid = empty.model_copy(update={"patch_sha256": "0" * 64})
    with pytest.raises(DeliveryRejected, match="digest_mismatch"):
        assemble(bare, base, (invalid,), ("a",), message="x", at=now)


def test_repository_commands_are_not_run(repo: tuple[Path, str, Path, Path]) -> None:
    bare, base, before, after = repo
    marker = bare.parent / "executed"
    script = bare.parent / "trigger"
    script.write_text("#!/bin/sh\ntouch " + str(marker) + "\n")
    script.chmod(0o755)
    hooks = bare.parent / "hooks"
    hooks.mkdir()
    (hooks / "reference-transaction").symlink_to(script)
    git(bare, "config", "core.hooksPath", str(hooks))
    git(bare, "config", "core.fsmonitor", str(script))
    git(bare, "config", "filter.test.clean", str(script))
    (after / ".gitattributes").write_text("* filter=test\n")
    (after / "old").write_text("new\n")
    patch = compute_diff(before, after, allowed_files=("**",)).patch
    tree = apply_patch(bare, base, patch)
    head = commit_tree(bare, tree, base, message="x", at=datetime(2026, 1, 1, tzinfo=UTC))
    keep(bare, "refs/aegisflow/test/1", head)
    assert not marker.exists()


def test_mode_change_and_topological_tie(repo: tuple[Path, str, Path, Path]) -> None:
    bare, base, before, after = repo
    (after / "old").chmod(0o755)
    patch = compute_diff(before, after, allowed_files=("**",)).patch
    tree = apply_patch(bare, base, patch)
    report = compare_trees(bare, base, tree, (TaskGrant(key="a", allowed_files=("old",)),))
    assert len(report.changes) == 1
    assert report.changes[0].kind == "mode"
    assert (report.changes[0].old_mode, report.changes[0].new_mode) == ("100644", "100755")
    a = checkpoint("a", patch, base, tree, ("old",))
    b = checkpoint("b", b"", tree, tree, ("**",), ("a",))
    c = checkpoint("c", b"", base, base, ("**",))
    result = assemble(
        bare, base, (c, b, a), ("a", "b", "c"), message="x", at=datetime(2026, 1, 1, tzinfo=UTC)
    )
    assert result.order == ("a", "b", "c")


def test_dependency_cycle_and_undecodable_name(repo: tuple[Path, str, Path, Path]) -> None:
    bare, base, _, _ = repo
    a = checkpoint("a", b"", base, base, ("**",), ("b",))
    b = checkpoint("b", b"", base, base, ("**",), ("a",))
    with pytest.raises(DeliveryRejected, match="dependency_invalid"):
        assemble(bare, base, (a, b), ("a", "b"), message="x", at=datetime(2026, 1, 1, tzinfo=UTC))
    index = bare.parent / "index"
    run_git(bare, "read-tree", base, index=index)
    blob = run_git(bare, "hash-object", "-w", "--stdin", input=b"content").strip()
    run_git(bare, "update-index", "-z", "--index-info", input=b"100644 " + blob + b"\tx\xff\0", index=index)
    tree = run_git(bare, "write-tree", index=index).strip().decode()
    report = compare_trees(bare, base, tree, (TaskGrant(key="a", allowed_files=("**",)),))
    assert report.forbidden == ("x\\xff",)
