"""Dựng repo REQ-071 với commit có thể tái lập."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

TEMPLATE = (
    Path(__file__).resolve().parents[1] / "backend/tests/fixtures/req071/template"
)
COMMIT_MESSAGE = "REQ-071 notes baseline"
FIXED_DATE = "2024-01-01T00:00:00+00:00"


def _git(repository: Path, *args: str, env: dict[str, str]) -> str:
    command = ["git", "-c", "core.hooksPath=/dev/null", *args]
    result = subprocess.run(
        command,
        cwd=repository,
        env=env,
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return result.stdout.strip()


def _git_env() -> dict[str, str]:
    return {
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_NAME": "AegisFlow Fixture",
        "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
        "GIT_COMMITTER_NAME": "AegisFlow Fixture",
        "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
        "GIT_AUTHOR_DATE": FIXED_DATE,
        "GIT_COMMITTER_DATE": FIXED_DATE,
        "PATH": os.environ.get("PATH", ""),
    }


def _template_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        relative = path.relative_to(root).as_posix().encode()
        mode = (
            b"755" if path.stat().st_mode & stat.S_IXUSR else b"644"
        )  # không theo umask của máy
        digest.update(relative + b"\0" + mode + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


def build(target: Path) -> dict[str, str]:
    target = target.resolve()
    if target.exists() and any(target.iterdir()):
        raise ValueError("target must be new or empty")
    target.mkdir(parents=True, exist_ok=True)
    for item in TEMPLATE.iterdir():
        destination = target / item.name
        if item.is_dir():
            shutil.copytree(item, destination)
        else:
            shutil.copy2(item, destination)
    template_digest = _template_digest(target)

    environment = _git_env()
    _git(target, "init", "--initial-branch=main", env=environment)
    _git(target, "add", "--all", "--", ".", env=environment)
    _git(target, "commit", "--no-verify", "-m", COMMIT_MESSAGE, env=environment)
    commit = _git(target, "rev-parse", "HEAD", env=environment)
    tree = _git(target, "show", "-s", "--format=%T", commit, env=environment)
    seed = target / "data/seed.json"
    return {
        "commit": commit,
        "tree": tree,
        "seedSha256": hashlib.sha256(seed.read_bytes()).hexdigest(),
        "templateSha256": template_digest,
    }


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("usage: build-req071.py <new directory>")
    print(json.dumps(build(Path(sys.argv[1])), sort_keys=True))


if __name__ == "__main__":
    main()
