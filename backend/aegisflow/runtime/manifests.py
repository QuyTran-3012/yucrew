"""Chỉ đọc manifest có giới hạn từ volume đang chạy."""

import tarfile

from pydantic import TypeAdapter, ValidationError

from aegisflow.context.source_tree import is_protected
from aegisflow.contracts.artifacts import RepoPath
from aegisflow.library.packages import PackageRejected, ecosystem
from aegisflow.runtime.docker import Docker
from aegisflow.runtime.sandbox import Snapshot
from aegisflow.runtime.tree import TreeRejected, _helper, _name

_COMMAND = (
    r"cd /workspace && find . -type d \( -name .git -o -name node_modules -o -name .venv \) -prune "
    r"-o \( -name package.json -o -name pyproject.toml -o -name 'requirements*.txt' "
    r"-o -name Cargo.toml \) -print0 | tar --null --no-recursion -T - -cf -"
)

_PATH = TypeAdapter(RepoPath)


def read(docker: Docker, snapshot: Snapshot) -> dict[str, bytes]:
    result = {}
    total = 0
    with _helper(
        docker,
        ((snapshot.volume, "/workspace", True),),
        ("sh", "-c", _COMMAND),
        stdout=True,
        timeout=10,
    ) as pipe:
        assert pipe is not None
        with tarfile.open(fileobj=pipe, mode="r|") as archive:
            for entry in archive:
                try:
                    name = _PATH.validate_python(_name(entry.name.removeprefix("./")))
                except (ValidationError, TreeRejected):
                    raise PackageRejected("manifest_invalid", ()) from None
                if entry.isdir():
                    continue
                if ecosystem(name) is None or is_protected(name) or not entry.isfile() or name in result:
                    raise PackageRejected("manifest_invalid", (name,))
                total += entry.size
                if entry.size < 0 or len(result) >= 1000 or entry.size > 4 * 1024**2 or total > 64 * 1024**2:
                    raise PackageRejected("manifest_limit", (name,))
                source = archive.extractfile(entry)
                assert source is not None
                result[name] = source.read(entry.size)
    return result
