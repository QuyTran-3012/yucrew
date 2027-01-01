import pytest

from aegisflow.context.source_tree import SourceTree
from aegisflow.runtime.checkout import checkout
from tests.context.conftest import repo as repo


def test_checkout_blob_bytes_and_mode(repo, tmp_path):
    root, git, commit = repo
    commit({"file": b"\0bytes", ".env": b"private"})
    (root / "file").chmod(0o755)
    git("add", "file")
    git("commit", "-qm", "mode")
    target = tmp_path / "out"
    target.mkdir()
    result = checkout(SourceTree(root, git("rev-parse", "HEAD")), target)
    assert (target / "file").read_bytes() == b"\0bytes"
    assert (target / "file").stat().st_mode & 0o111
    assert result.skipped == ((".env", "protected"),)


def test_checkout_attributes_and_speed(repo, tmp_path):
    import time

    root, git, commit = repo
    files = {f"dir/file-{index}": b"data\r\n" for index in range(5000)}
    files[".gitattributes"] = b"*.txt filter=evil diff=evil\nignored export-ignore\n"
    files["ignored"] = b"present"
    files["file.txt"] = b"raw\r\n"
    sha = commit(files)
    marker = tmp_path / "marker"
    git("config", "filter.evil.smudge", f"touch {marker}")
    git("config", "diff.evil.textconv", f"touch {marker}")
    git("config", "core.autocrlf", "true")
    target = tmp_path / "target"
    target.mkdir()
    start = time.monotonic()
    result = checkout(SourceTree(root, sha), target)
    assert time.monotonic() - start < 5
    assert result.files == 5003
    assert (target / "ignored").read_bytes() == b"present"
    assert (target / "file.txt").read_bytes() == b"raw\r\n"
    assert (target / "dir/file-1").read_bytes() == b"data\r\n"
    assert not marker.exists()


def test_checkout_empties_target_on_blob_error(repo, tmp_path, monkeypatch):
    import pytest

    from aegisflow.context.source_tree import SourceRejected
    from aegisflow.runtime import checkout as checkout_module

    root, _, commit = repo
    tree = SourceTree(root, commit({"a": b"a", "b": b"b"}))
    original = tree._git
    calls = 0

    def broken(*args, **kwargs):
        nonlocal calls
        if args[0] == "cat-file":
            calls += 1
            if calls == 2:
                assert (target / "a").exists()
                return b"invalid"
        return original(*args, **kwargs)

    monkeypatch.setattr(checkout_module, "MAX_BATCH_BYTES", 1)
    monkeypatch.setattr(tree, "_git", broken)
    target = tmp_path / "target"
    target.mkdir()
    with pytest.raises(SourceRejected, match="git_failed"):
        checkout(tree, target)
    assert calls == 2
    assert list(target.iterdir()) == []


def test_checkout_skips_keys_but_not_ordinary_names(repo, tmp_path):
    root, _, commit = repo
    tree = SourceTree(root, commit({"id_utils.py": b"code", "keys/id_rsa": b"private"}))
    target = tmp_path / "target"
    target.mkdir()
    result = checkout(tree, target)
    assert result.skipped == (("keys/id_rsa", "protected"),)
    assert (target / "id_utils.py").read_bytes() == b"code"
    assert not (target / "keys").exists()


def test_checkout_skips_links_large_files_and_unsafe_names(repo, tmp_path, monkeypatch):
    from aegisflow.runtime import checkout as checkout_module

    root, git, commit = repo
    commit({"small": b"ok", "large": b"x" * 65})
    (root / "link").symlink_to("small")
    git("add", "link")
    git("commit", "-qm", "link")
    oid = git("rev-parse", "HEAD")
    git("update-index", "--add", "--cacheinfo", f"160000,{oid},module")
    git("commit", "-qm", "module")
    monkeypatch.setattr(checkout_module, "MAX_BATCH_BYTES", 64)
    target = tmp_path / "target"
    target.mkdir()
    result = checkout(SourceTree(root, git("rev-parse", "HEAD")), target)
    assert set(result.skipped) == {("large", "too_large"), ("link", "symlink"), ("module", "submodule")}
    assert [path.name for path in target.iterdir()] == ["small"]


def test_checkout_can_preserve_safe_committed_links(repo, tmp_path):
    import os

    root, git, commit = repo
    commit({"small": b"inside"})
    (root / "link").symlink_to("small")
    git("add", "link")
    git("commit", "-qm", "link")
    target = tmp_path / "exported"
    target.mkdir()
    report = checkout(SourceTree(root, git("rev-parse", "HEAD")), target, preserve_links=True)
    assert report.skipped == ()
    assert os.readlink(target / "link") == "small"


@pytest.mark.parametrize("include_invalid", [False, True])
def test_checkout_preserves_only_safe_members_of_committed_link_graph(
    repo, tmp_path, monkeypatch, include_invalid
):
    import os
    from pathlib import Path

    root, git, commit = repo
    commit({"code": b"old"})
    targets = {
        "absolute": "/outside",
        "escape": "../outside",
        "loop-a": "loop-b",
        "loop-b": "loop-a",
        "through-absolute": "absolute/child",
        "through-loop": "loop-a",
        "safe": "code",
        "safe-chain": "safe",
    }
    for path, target in targets.items():
        (root / path).symlink_to(target)
    if include_invalid:
        (root / "through-invalid").symlink_to("invalid-target")
        os.symlink(bytes([255]), os.fsencode(root / "invalid-target"))
    git("add", "-A")
    git("commit", "-qm", "committed links")
    original = Path.symlink_to
    created = []

    def create(path, target, *args, **kwargs):
        created.append(path.name)
        return original(path, target, *args, **kwargs)

    monkeypatch.setattr(Path, "symlink_to", create)
    target = tmp_path / "out"
    target.mkdir()
    report = checkout(SourceTree(root, git("rev-parse", "HEAD")), target, preserve_links=True)
    skipped = set(targets) - {"safe", "safe-chain"}
    if include_invalid:
        skipped.update(("invalid-target", "through-invalid"))
    assert set(report.skipped) == {(name, "symlink") for name in skipped}
    assert set(created) == {"safe", "safe-chain"}
    assert report.files == 3
    assert report.bytes == len(b"old") + len(b"code") + len(b"safe")
    assert os.readlink(target / "safe") == "code"
    assert os.readlink(target / "safe-chain") == "safe"
    assert all(not os.path.lexists(target / name) for name in skipped)
    assert (target / "code").read_bytes() == b"old"
