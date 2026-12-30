"""Đọc đúng manifest từ volume giả, không cần Docker."""

import io
import tarfile
from contextlib import contextmanager
from types import SimpleNamespace
from typing import cast

import pytest

from aegisflow.runtime.docker import Docker


def test_manifest_snapshot_reads_packages_only_and_refuses_links(monkeypatch):
    from aegisflow.library.packages import PackageRejected
    from aegisflow.runtime import manifests
    from aegisflow.runtime.sandbox import Snapshot

    def run(link=False, unsafe=False):
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w") as archive:
            entry = tarfile.TarInfo("bad" + chr(10) + "/package.json" if unsafe else "./package.json")
            if link:
                entry.type = tarfile.SYMTYPE
                entry.linkname = "other"
                archive.addfile(entry)
            else:
                entry.size = 2
                archive.addfile(entry, io.BytesIO(b"{}"))
        stream.seek(0)

        @contextmanager
        def helper(*args, **kwargs):
            assert kwargs["timeout"] == 10
            assert "node_modules" in args[2][-1]
            yield stream

        monkeypatch.setattr(manifests, "_helper", helper)
        return manifests.read(cast(Docker, SimpleNamespace()), Snapshot(volume="fake", tree_digest="a" * 64))

    assert run() == {"package.json": b"{}"}
    with pytest.raises(PackageRejected, match="manifest_invalid") as caught:
        run(True)
    assert caught.value.paths == ("package.json",)
    with pytest.raises(PackageRejected, match="manifest_invalid") as caught:
        run(unsafe=True)
    assert caught.value.paths == ()


def test_manifest_command_selects_nested_requirements_and_excludes_installed_packages(tmp_path):
    import shlex
    import subprocess

    from aegisflow.runtime.manifests import _COMMAND

    (tmp_path / "app").mkdir()
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "app/requirements-dev.txt").write_text("httpx==1\n")
    (tmp_path / "package.json").write_text("{}")
    (tmp_path / "node_modules/package.json").write_text("{}")
    command = _COMMAND.replace("cd /workspace", "cd " + shlex.quote(str(tmp_path)), 1)
    result = subprocess.run(("sh", "-c", command), capture_output=True, check=True, timeout=10)
    with tarfile.open(fileobj=io.BytesIO(result.stdout)) as archive:
        assert sorted(member.name for member in archive) == ["./app/requirements-dev.txt", "./package.json"]
