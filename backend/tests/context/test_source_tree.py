import pytest

from aegisflow.context.source_tree import SourceRejected, SourceTree, is_protected


def test_git_read_stops_when_stage_is_cancelled(tmp_path, monkeypatch):
    from aegisflow.context import source_tree

    processes = []

    class Process:
        def __enter__(self):
            processes.append(self)
            return self

        def __exit__(self, *args):
            pass

        def kill(self):
            self.killed = True

        def communicate(self):
            return b"", b""

    monkeypatch.setattr(source_tree.subprocess, "Popen", lambda *args, **kwargs: Process())
    with pytest.raises(SourceRejected, match="git_failed"):
        SourceTree(tmp_path, "a" * 40, stop=lambda: True).paths()
    assert processes[0].killed


def test_git_batch_succeeds_with_stop_callback(repo):
    root, _, commit = repo
    sha = commit({"src/a.py": b"print(1)\n"})
    tree = SourceTree(root, sha, stop=lambda: False)
    values, refused = tree.read_many(("src/a.py",))
    assert values == {"src/a.py": b"print(1)\n"} and not refused


def test_revision_and_rejections(repo):
    root, _, commit = repo
    sha = commit({"a.txt": b"old", "binary": b"a\0b", "large": b"12345"})
    commit({"a.txt": b"new"})
    (root / "a.txt").write_text("working")
    tree = SourceTree(root, sha)
    assert tree.read("a.txt") == b"old"
    for path, code, limit in (
        ("binary", "binary", 100),
        ("large", "too_large", 2),
        ("missing", "path_missing", 100),
    ):
        with pytest.raises(SourceRejected) as exc:
            tree.read(path, limit)
        assert exc.value.code == code
    with pytest.raises(SourceRejected, match="revision_missing"):
        SourceTree(root, "0" * 40).paths()


def test_protected_patterns():
    for name in (
        ".git/x",
        ".env",
        "config/.ENV.local",
        "x.pem",
        "x.key",
        "id_ed25519",
        "credentials.json",
        ".npmrc",
        ".netrc",
    ):
        assert is_protected(name)
    assert not is_protected(".env.example")
    assert not is_protected("src/id_utils.py")


def test_special_entries_and_names(repo):
    import os

    root, git, commit = repo
    commit({"space Việt.txt": b"ok", "line\nname": b"no"})
    os.symlink("space Việt.txt", root / "link")
    bad = os.fsencode(root) + b"/bad-\xff"
    with open(bad, "wb") as file:
        file.write(b"bad")
    git("add", "-A")
    git("update-index", "--add", "--cacheinfo", "160000," + "1" * 40 + ",sub")
    git("commit", "-qm", "special")
    tree = SourceTree(root, git("rev-parse", "HEAD"))
    assert tree.read("space Việt.txt") == b"ok"
    assert tree.ignored == 2
    for path, code in (("link", "symlink"), ("sub", "submodule"), (".env", "protected")):
        with pytest.raises(SourceRejected) as exc:
            tree.read(path)
        assert exc.value.code == code


def test_oversize_does_not_fetch_blob(repo, monkeypatch):
    root, _, commit = repo
    tree = SourceTree(root, commit({"large": b"12345"}))
    tree.paths()
    monkeypatch.setattr(tree, "_git", lambda *args: pytest.fail("unexpected blob fetch"))
    with pytest.raises(SourceRejected, match="too_large"):
        tree.read("large", 4)


def test_git_does_not_execute_repo_hooks_or_filters(repo):
    root, git, commit = repo
    marker = root / "marker"
    sha = commit({".gitattributes": b"*.txt filter=trap diff=trap\n", "file.txt": b"safe"})
    hook = root / ".git/hooks/post-checkout"
    hook.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
    hook.chmod(0o755)
    git("config", "filter.trap.smudge", f"touch '{marker}'")
    git("config", "diff.trap.textconv", f"touch '{marker}'")
    assert SourceTree(root, sha).read("file.txt") == b"safe"
    assert not marker.exists()


def test_tree_limit(repo, monkeypatch):
    root, _, commit = repo
    tree = SourceTree(root, commit({"a": b"ok"}))
    record = b"100644 blob " + b"a" * 40 + b" 1\ta\0"
    monkeypatch.setattr(tree, "_git", lambda *args: record * 50001)
    with pytest.raises(SourceRejected, match="tree_too_large"):
        tree.paths()


def test_only_the_named_repository_is_read(repo, monkeypatch):
    root, _, commit = repo
    sha = commit({"a": b"ok", "inner/b": b"ok"})
    with pytest.raises(SourceRejected, match="revision_missing"):
        SourceTree(root / "inner", sha).paths()
    monkeypatch.setenv("GIT_DIR", str(root / "elsewhere"))
    assert SourceTree(root, sha).read("a") == b"ok"


def test_read_many_batches_and_reports_refusals(repo, monkeypatch):
    root, _, commit = repo
    files = {f"f/{i:04}.txt": b"ok" for i in range(2000)}
    files["binary"] = b"\0"
    tree = SourceTree(root, commit(files))
    tree.paths()
    import subprocess

    real_run = subprocess.run
    calls = []

    def record(*args, **kwargs):
        calls.append(args[0])
        return real_run(*args, **kwargs)

    monkeypatch.setattr(subprocess, "run", record)
    data, refused = tree.read_many((*files, ".env", "missing"), 100)
    assert len(data) == 2000
    assert all(value == b"ok" for value in data.values())
    assert refused == {"binary": "binary", ".env": "protected", "missing": "path_missing"}
    assert len(calls) == 1
    assert "cat-file" in calls[0] and "--batch" in calls[0]


def test_read_many_total_limit(repo, monkeypatch):
    import aegisflow.context.source_tree as module

    root, _, commit = repo
    tree = SourceTree(root, commit({"a": b"123", "b": b"456", "c": b"7"}))
    monkeypatch.setattr(module, "MAX_BATCH_BYTES", 5)
    data, refused = tree.read_many(("a", "b", "c"))
    assert data == {"a": b"123"}
    assert refused == {"b": "too_large", "c": "too_large"}


def test_explicit_tree_object_keeps_protected_reads(repo):
    from aegisflow.context.source_tree import SourceTree

    root, git, commit = repo
    sha = commit({"package.json": b"{}"})
    revision = git("rev-parse", sha + "^{tree}")
    tree = SourceTree(root, revision, object_kind="tree")
    assert tree.read("package.json") == b"{}"
    with pytest.raises(SourceRejected, match="protected"):
        tree.read(".env")


def test_package_manifest_ignores_only_unchanged_unreadable_base(repo):
    from aegisflow.library.packages import PackageRejected, manifests, readable_snapshot, result_manifests

    root, _, commit = repo
    base = SourceTree(root, commit({"package.json": b"\0", "requirements.txt": b"old==1"}))
    before = manifests(base)
    assert "package.json" not in before
    assert readable_snapshot(base, before, {"package.json": b"\0"}) == {}
    assert readable_snapshot(base, before, {"package.json": b"\0a"}) == {"package.json": b"\0a"}
    revision = commit({"other.txt": b"changed"})
    assert result_manifests(base, revision) == before
    revision = commit({"package.json": b"\0a"})
    with pytest.raises(PackageRejected, match="manifest_invalid") as caught:
        result_manifests(base, revision)
    assert caught.value.paths == ("package.json",)
