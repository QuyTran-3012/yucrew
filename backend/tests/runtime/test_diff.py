import subprocess

from aegisflow.runtime.diff import compute_diff


def test_patch_round_trip(tmp_path):
    before = tmp_path / "before"
    after = tmp_path / "after"
    before.mkdir()
    after.mkdir()
    (before / "gone").write_bytes(b"old")
    (before / "edit").write_bytes(b"old\n")
    (after / "edit").write_bytes(b"new")
    (after / "empty").touch()
    (after / "binary").write_bytes(b"\0new")
    (after / "run").write_bytes(b"yes\n")
    (after / "run").chmod(0o755)
    result = compute_diff(before, after, allowed_files=("**",), ignored=())
    assert result.changed_files == ("binary", "edit", "empty", "gone", "run")
    for args in (("--check",), ()):
        subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", "apply", *args],
            cwd=before,
            input=result.patch,
            check=True,
            timeout=10,
            env={"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"},
        )
    assert {p.name: p.read_bytes() for p in before.iterdir()} == {
        p.name: p.read_bytes() for p in after.iterdir()
    }
    assert (before / "run").stat().st_mode & 0o111


def test_names_modes_ignored_and_outside(tmp_path):
    before, after = tmp_path / "before", tmp_path / "after"
    before.mkdir()
    after.mkdir()
    for root in (before, after):
        (root / "unchanged").write_bytes(b"line\r\n")
        (root / "mode").write_bytes(b"x")
        (root / "node_modules").mkdir()
        (root / "node_modules" / "tracked").write_bytes(b"old")
    (after / "mode").chmod(0o755)
    (after / "node_modules" / "tracked").write_bytes(b"new")
    (after / "coverage").mkdir()
    (after / "coverage" / "ignored").write_bytes(b"x")
    (after / 'Việt " space').write_bytes(b"no newline")
    (after / ".env").write_bytes(b"private")
    result = compute_diff(before, after, allowed_files=("**",))
    assert result.changed_files == (".env", 'Việt " space', "mode", "node_modules/tracked")
    assert result.outside == (".env",)
    subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "apply", "--check"],
        cwd=before,
        input=result.patch,
        check=True,
        timeout=10,
        env={"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"},
    )
    subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "apply"],
        cwd=before,
        input=result.patch,
        check=True,
        timeout=10,
        env={"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"},
    )
    assert (before / 'Việt " space').read_bytes() == b"no newline"
    assert (before / "mode").stat().st_mode & 0o111
    assert (before / "node_modules" / "tracked").read_bytes() == b"new"


def test_symlink_is_rejected(tmp_path):
    import pytest

    from aegisflow.runtime.diff import DiffRejected

    before, after = tmp_path / "before", tmp_path / "after"
    before.mkdir()
    after.mkdir()
    (after / "link").symlink_to("missing")
    with pytest.raises(DiffRejected) as error:
        compute_diff(before, after, allowed_files=("**",))
    assert error.value.code == "symlink"
    assert error.value.path == "link"


def test_untouched_is_empty(tmp_path):
    before, after = tmp_path / "before", tmp_path / "after"
    before.mkdir()
    after.mkdir()
    (before / "file").write_bytes(b"same")
    (after / "file").write_bytes(b"same")
    result = compute_diff(before, after, allowed_files=())
    assert result.patch == b"" and result.changed_files == ()


def test_ignored_files_are_counted_without_paths(tmp_path):
    before, after = tmp_path / "before", tmp_path / "after"
    before.mkdir()
    after.mkdir()
    (after / ".next").mkdir()
    (after / ".next" / "cache").write_text("generated")
    result = compute_diff(before, after, allowed_files=("**",))
    assert result.patch == b""
    assert result.omitted_files == 1


def test_large_diff_and_file_count_rejected(tmp_path):
    import pytest

    from aegisflow.runtime.diff import DiffRejected

    before, after = tmp_path / "before", tmp_path / "after"
    before.mkdir()
    after.mkdir()
    for index in range(2001):
        (after / str(index)).touch()
    with pytest.raises(DiffRejected, match="diff_too_large"):
        compute_diff(before, after, allowed_files=("**",))
    for path in after.iterdir():
        path.unlink()
    (after / "large").write_bytes(b"x" * (5 * 1024 * 1024 + 1))
    with pytest.raises(DiffRejected, match="diff_too_large"):
        compute_diff(before, after, allowed_files=("**",))


def test_patch_deterministic_in_distinct_directories(tmp_path):
    results = []
    for name in ("first", "second"):
        root = tmp_path / name
        before, after = root / "before", root / "after"
        before.mkdir(parents=True)
        after.mkdir()
        (before / "file with space").write_bytes(b"old\n")
        (after / "file with space").write_bytes(b"new\n")
        results.append(compute_diff(before, after, allowed_files=("**",)).patch)
    assert results[0] == results[1]


def test_diff_does_not_run_configured_drivers(tmp_path, monkeypatch):
    marker = tmp_path / "marker"
    config = tmp_path / "gitconfig"
    config.write_text(f'[diff]\n external = touch {marker}\n[diff "evil"]\n textconv = touch {marker}\n')
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    before, after = tmp_path / "before", tmp_path / "after"
    before.mkdir()
    after.mkdir()
    for root in (before, after):
        (root / ".gitattributes").write_text("*.txt filter=evil diff=evil\n")
    (before / "file.txt").write_bytes(b"before\r\n")
    (after / "file.txt").write_bytes(b"after\r\n")
    result = compute_diff(before, after, allowed_files=("**",))
    assert result.changed_files == ("file.txt",)
    assert result.patch
    assert not marker.exists()


def test_protected_is_outside_and_ignored_names_only_cover_directories(tmp_path):
    before, after = tmp_path / "before", tmp_path / "after"
    before.mkdir()
    after.mkdir()
    (after / "id_rsa").write_bytes(b"changed")
    (after / "coverage").write_bytes(b"a file, not a directory")
    result = compute_diff(before, after, allowed_files=("**",))
    assert result.changed_files == ("coverage", "id_rsa")
    assert result.outside == ("id_rsa",)
