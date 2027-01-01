"""Tính patch từ hai cây tệp."""

import hashlib
import os
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path, PurePosixPath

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
    root: Path,
    *,
    before: Path | None,
    ignored: tuple[str, ...],
    omitted: list[int] | None = None,
    allow_links: bool = False,
) -> dict[str, tuple[str, bool | None]]:
    found = {}
    for directory, dirs, files in os.walk(root, followlinks=False):
        base = Path(directory)
        for name in sorted(dirs + files):
            path = base / name
            rel = path.relative_to(root).as_posix()
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode):
                if not allow_links:
                    raise DiffRejected("symlink", rel)
                found[rel] = (os.readlink(path), None)
                if name in dirs:
                    dirs.remove(name)
                continue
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


def _gitignored_links(root: Path, paths: tuple[str, ...]) -> set[str]:
    """Chỉ hỏi luật ignore trong cây không có link; không đọc cấu hình Git của agent."""
    if not paths:
        return set()
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL="/dev/null",
    )
    with tempfile.TemporaryDirectory(prefix="aegisflow-ignore-") as temporary:
        git_dir = Path(temporary)
        (git_dir / "objects").mkdir()
        (git_dir / "refs").mkdir()
        (git_dir / "HEAD").write_text("ref: refs/heads/work\n")
        try:
            result = subprocess.run(
                (
                    "git",
                    "--git-dir=" + str(git_dir),
                    "--work-tree=" + str(root),
                    "-c",
                    "core.hooksPath=/dev/null",
                    "-c",
                    "core.excludesFile=/dev/null",
                    "check-ignore",
                    "--no-index",
                    "-z",
                    "--stdin",
                ),
                cwd=root,
                env=env,
                input=b"".join(path.encode() + b"\0" for path in paths),
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise DiffRejected("git_failed") from None
        if result.returncode not in (0, 1):
            raise DiffRejected("git_failed")
        return {path.decode("utf-8") for path in result.stdout.split(b"\0") if path}


def _reject_skipped_link_changes(root: Path, links: dict[str, str], skipped: tuple[str, ...]) -> None:
    """Link committed bị bỏ qua vẫn là đường dẫn đã có trong Git, không phải file mới."""
    link_paths = set(links)
    for path in links:
        link_paths.update(str(parent) for parent in PurePosixPath(path).parents)
    for name in skipped:
        if name in link_paths:
            raise DiffRejected("symlink", name)
        current = root
        parts = PurePosixPath(name).parts
        for index, part in enumerate(parts):
            current = current / part
            prefix = current.relative_to(root).as_posix()
            if prefix in links:
                raise DiffRejected("symlink", name)
            try:
                mode = current.lstat().st_mode
            except FileNotFoundError:
                break
            if index == len(parts) - 1 or not stat.S_ISDIR(mode):
                raise DiffRejected("symlink", name)


def compute_diff(
    before: Path,
    after: Path,
    *,
    allowed_files: tuple[str, ...],
    ignored: tuple[str, ...] = IGNORED,
    links: dict[str, str] | None = None,
    skipped_links: tuple[str, ...] = (),
) -> WorkDiff:
    _reject_skipped_link_changes(after, links or {}, skipped_links)
    old = _files(before, before=None, ignored=(), allow_links=True)
    omitted = [0]
    new = _files(after, before=before, ignored=ignored, omitted=omitted)
    tracked = set(old)
    for path in old:
        tracked.update(parent.as_posix() for parent in Path(path).parents)
    gitignored = _gitignored_links(after, tuple(path for path in (links or {}) if path not in tracked))
    for path, link in (links or {}).items():
        parts = Path(path).parts
        if path in gitignored or any(
            part in ignored and not os.path.lexists(before / Path(*parts[: index + 1]))
            for index, part in enumerate(parts)
        ):
            omitted[0] += 1
            continue
        new[path] = (link, None)
    changed = tuple(sorted(path for path in old.keys() | new.keys() if old.get(path) != new.get(path)))
    for path in changed:
        if (path in old and old[path][1] is None) or (path in new and new[path][1] is None):
            raise DiffRejected("symlink", path)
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
