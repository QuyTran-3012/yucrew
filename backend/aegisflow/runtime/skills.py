"""Chụp bản sao skill và kiểm tra digest trước khi đưa vào sandbox."""

import os
import re
import stat
from collections.abc import Mapping
from pathlib import Path
from tempfile import TemporaryDirectory

from aegisflow.api.secret_filter import find_secrets
from aegisflow.context.config import ConfigError, skill_digest
from aegisflow.context.source_tree import is_protected
from aegisflow.contracts.skills import MAX_STAGE_SKILLS
from aegisflow.runtime.docker import Docker
from aegisflow.runtime.sandbox import Grant, Snapshot
from aegisflow.runtime.tree import import_tree


def _copy(fd: int, destination: Path, size: list[int]) -> None:
    with os.scandir(fd) as entries:
        for entry in entries:
            try:
                child = os.open(entry.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            except OSError:
                raise ConfigError("skill_symlink", "skill") from None
            try:
                mode = os.fstat(child).st_mode
                target = destination / entry.name
                if stat.S_ISDIR(mode):
                    target.mkdir()
                    _copy(child, target, size)
                elif stat.S_ISREG(mode):
                    with os.fdopen(child, "rb", closefd=False) as source, target.open("wb") as output:
                        while chunk := source.read(65536):
                            size[0] += len(chunk)
                            if size[0] > 5 * 1024 * 1024:
                                raise ConfigError("skill_too_large", "skill")
                            output.write(chunk)
                    target.chmod(0o700 if mode & stat.S_IXUSR else 0o600)
                else:
                    raise ConfigError("skill_invalid", "skill")
            finally:
                os.close(child)


def skills_volume(
    docker: Docker, grant: Grant, skills: Mapping[str, tuple[Path, str]], *, image: str
) -> Snapshot:
    if len(skills) > MAX_STAGE_SKILLS:
        raise ConfigError("skill_limit", "skill")
    with TemporaryDirectory(prefix="aegisflow-skills-") as temporary:
        root = Path(temporary)
        for name, (source, expected) in sorted(skills.items()):
            if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", name) or name in {".", ".."}:
                raise ConfigError("skill_invalid", "skill")
            try:
                fd = os.open(source, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            except OSError:
                raise ConfigError("skill_missing", "skill") from None
            try:
                destination = root / name
                destination.mkdir()
                _copy(fd, destination, [0])
            finally:
                os.close(fd)
            if skill_digest(destination) != expected:
                raise ConfigError("skill_changed", "skill")
            for path in destination.rglob("*"):
                if is_protected(path.relative_to(destination).as_posix()):
                    raise ConfigError("skill_protected", "skill")
                if path.is_file() and find_secrets(path.read_bytes()):
                    raise ConfigError("skill_secret", "skill")
        return import_tree(docker, root, grant, image=image)
