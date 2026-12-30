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
