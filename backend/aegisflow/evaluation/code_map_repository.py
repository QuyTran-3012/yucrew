"""Chuẩn bị bản sao độc lập cho phép đo."""

from __future__ import annotations

import os
import subprocess
import tarfile
import tempfile
from collections.abc import Mapping
from pathlib import Path

PINNED_REVISION = "0f36201198d0bf012b7db856d3a626ea7dadf3c1"


def validate_source_repository(source: Path) -> None:
    try:
        subprocess.run(
            ("git", "-c", "core.hooksPath=/dev/null", "cat-file", "-e", PINNED_REVISION + "^{commit}"),
            cwd=source.resolve(strict=True),
            env={key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
            | {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0"},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=120,
        )
    except (OSError, subprocess.SubprocessError):
        raise ValueError("measurement_source_revision_unavailable") from None


def export_repository(source: Path, destination: Path, *, overlay: Mapping[str, str] | None = None) -> str:
    source = source.resolve()
    parent = destination.parent.resolve(strict=True)
    destination = parent / destination.name
    if destination.exists() or destination.is_symlink() or destination.is_relative_to(source):
        raise ValueError("invalid_destination")
    validate_source_repository(source)
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")} | {
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_AUTHOR_NAME": "AegisFlow Benchmark",
        "GIT_COMMITTER_NAME": "AegisFlow Benchmark",
        "GIT_AUTHOR_EMAIL": "benchmark@" + "example.invalid",
        "GIT_COMMITTER_EMAIL": "benchmark@" + "example.invalid",
        "GIT_AUTHOR_DATE": "1767225600 +0000",
        "GIT_COMMITTER_DATE": "1767225600 +0000",
    }

    def git(cwd: Path, *arguments: str, stdout=None) -> subprocess.CompletedProcess:
        return subprocess.run(
            ("git", "-c", "core.hooksPath=/dev/null", *arguments),
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=stdout if stdout is not None else subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
            timeout=120,
        )

    with tempfile.TemporaryFile() as archive:
        try:
            git(source, "archive", "--format=tar", PINNED_REVISION, stdout=archive)
        except (OSError, subprocess.SubprocessError):
            raise ValueError("measurement_source_revision_unavailable") from None
        archive.seek(0)
        destination.mkdir(mode=0o700)
        with tarfile.open(fileobj=archive, mode="r:") as tar:
            tar.extractall(destination, filter="data")
    for relative, content in (overlay or {}).items():
        target = destination / relative
        if target.is_absolute() is False or destination not in target.resolve().parents:
            raise ValueError("invalid_overlay_path")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    git(destination, "init", "--quiet")
    git(destination, "add", "--all")
    git(destination, "commit", "--quiet", "-m", "benchmark baseline")
    git(destination, "repack", "-ad", "--quiet")
    return git(destination, "rev-parse", "HEAD").stdout.decode("ascii").strip()
