"""Tính patch từ hai cây tệp."""

import hashlib
import os
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

from aegisflow.context.globs import matches
from aegisflow.context.source_tree import is_protected
from aegisflow.contracts.base import Contract, FrozenMap

IGNORED = (
    "node_modules",
    ".next",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    ".mypy_cache",
    "coverage",
)


class DiffRejected(ValueError):
    def __init__(self, code: str, path: str | None = None):
        self.code = code
        self.path = path
        super().__init__(code)


class WorkDiff(Contract):
    patch: bytes
    changed_files: tuple[str, ...]
    file_sha256: FrozenMap[str, str]
    outside: tuple[str, ...]
    omitted_files: int = 0


def _files(
    root: Path, *, before: Path | None, ignored: tuple[str, ...], omitted: list[int] | None = None
) -> dict[str, tuple[str, bool]]:
    found = {}
    for directory, dirs, files in os.walk(root, followlinks=False):
        base = Path(directory)
        for name in sorted(dirs + files):
            path = base / name
            rel = path.relative_to(root).as_posix()
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode):
                raise DiffRejected("symlink", rel)
            if before is not None and name in dirs and name in ignored and not (before / rel).exists():
                if omitted is not None:
                    for _, _, skipped in os.walk(path, followlinks=False):
                        omitted[0] += len(skipped)
                dirs.remove(name)
                continue
            if stat.S_ISREG(info.st_mode):
                digest = hashlib.sha256()
                with path.open("rb") as stream:
                    while chunk := stream.read(65536):
                        digest.update(chunk)
                found[rel] = (digest.hexdigest(), bool(info.st_mode & stat.S_IXUSR))
            elif not stat.S_ISDIR(info.st_mode):
                raise DiffRejected("type", rel)
    return found


def compute_diff(
    before: Path, after: Path, *, allowed_files: tuple[str, ...], ignored: tuple[str, ...] = IGNORED
) -> WorkDiff:
    old = _files(before, before=None, ignored=())
    omitted = [0]
    new = _files(after, before=before, ignored=ignored, omitted=omitted)
    changed = tuple(sorted(path for path in old.keys() | new.keys() if old.get(path) != new.get(path)))
    if len(changed) > 2000:
        raise DiffRejected("diff_too_large")
    outside = tuple(
        path
        for path in changed
        if is_protected(path) or not any(matches(path, pattern) for pattern in allowed_files)
    )
    if not changed:
        return WorkDiff(patch=b"", changed_files=(), file_sha256={}, outside=(), omitted_files=omitted[0])
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        for side, source, items in (("a", before, old), ("b", after, new)):
            (root / side).mkdir()
            for path in changed:
                if path in items:
                    dest = root / side / path
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source / path, dest)
                    dest.chmod(0o755 if items[path][1] else 0o644)
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update(
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL="/dev/null",
            GIT_ATTR_NOSYSTEM="1",
            GIT_TERMINAL_PROMPT="0",
            GIT_CEILING_DIRECTORIES=str(root),
            GIT_NO_LAZY_FETCH="1",
            GIT_NO_REPLACE_OBJECTS="1",
        )
        try:
            output = tempfile.TemporaryFile()
            result = subprocess.run(
                [
                    "git",
                    "-c",
                    "core.hooksPath=/dev/null",
                    "-c",
                    "core.attributesFile=/dev/null",
                    "diff",
                    "--no-index",
                    "--binary",
                    "--full-index",
                    "--no-renames",
                    "--no-ext-diff",
                    "--no-textconv",
                    "--no-color",
                    "--no-prefix",
                    "--",
                    "a",
                    "b",
                ],
                cwd=root,
                env=env,
                stdout=output,
                stderr=subprocess.DEVNULL,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise DiffRejected("git_failed") from None
        output.seek(0)
        patch = output.read(5 * 1024 * 1024 + 1)
        output.close()
        if result.returncode not in (0, 1):
            raise DiffRejected("git_failed")
        if len(patch) > 5 * 1024 * 1024:
            raise DiffRejected("diff_too_large")
        return WorkDiff(
            patch=patch,
            changed_files=changed,
            file_sha256={path: new[path][0] for path in changed if path in new},
            outside=outside,
            omitted_files=omitted[0],
        )
