import io
import subprocess
import tarfile

import pytest

from aegisflow.evaluation.code_map_repository import PINNED_REVISION, export_repository


def test_export_uses_pinned_revision_and_initializes_independent_repository(tmp_path, monkeypatch):
    source, outside = tmp_path / "source", tmp_path / "outside"
    source.mkdir()
    outside.mkdir()
    calls = []

    def run(args, *, cwd, env, stdin, stdout, stderr, check, timeout):
        calls.append((args, cwd))
        if "archive" in args:
            with tarfile.open(fileobj=stdout, mode="w") as tar:
                content = b"data\n"
                info = tarfile.TarInfo("src/example.py")
                info.size = len(content)
                tar.addfile(info, io.BytesIO(content))
        return subprocess.CompletedProcess(args, 0, stdout=b"f" * 40 + b"\n")

    monkeypatch.setattr(subprocess, "run", run)
    destination = outside / "snapshot"
    assert export_repository(source, destination) == "f" * 40
    assert (destination / "src/example.py").read_bytes() == b"data\n"
    assert PINNED_REVISION + "^{commit}" in calls[0][0]
    assert PINNED_REVISION in calls[1][0]
    assert [
        next(a for a in args if a in ("cat-file", "archive", "init", "add", "commit", "repack", "rev-parse"))
        for args, _ in calls
    ] == ["cat-file", "archive", "init", "add", "commit", "repack", "rev-parse"]
    assert calls[1][1] == source
    assert all(cwd == destination for _, cwd in calls[2:])


def test_export_refuses_existing_or_inside_source(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    with pytest.raises(ValueError, match="invalid_destination"):
        export_repository(source, source / "snapshot")
    with pytest.raises(ValueError, match="invalid_destination"):
        export_repository(source, source)
