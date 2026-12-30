"""Thư mục tạm chung cho worker cài thẳng và worker trong container."""

import fcntl
import json
import os
import shutil
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Protocol

from aegisflow.runtime.docker import DockerError


class MountInspector(Protocol):
    install_id: str

    def owned(self, kind: str) -> tuple[str, ...]: ...

    def run(self, *args: str) -> Any: ...


def _mounted(docker: MountInspector | None, root: Path) -> tuple[Path, ...] | None:
    if docker is None:
        return None
    paths = []
    for identifier in docker.owned("container"):
        for info in json.loads(docker.run("inspect", identifier).stdout):
            labels = info["Config"]["Labels"]
            if labels.get("aegisflow.install") != docker.install_id:
                raise ValueError("worker_mount_owner_invalid")
            for mount in info["Mounts"]:
                if mount["Type"] != "bind":
                    continue
                source = Path(mount["Source"])
                if labels.get("aegisflow.role") == "worker" and source == root.parent:
                    continue
                paths.append(source)
    return tuple(paths)


def temporary_path(data_dir: Path) -> Path:
    root = data_dir.absolute() / "tmp"
    # Socket cụ thể còn được kiểm tại Broker và PreviewRelay.
    if len(os.fsencode(root)) >= 100:
        raise ValueError("worker_tmp_path_long")
    if any(p.is_symlink() for p in (root, *root.parents)):
        raise ValueError("worker_tmp_invalid")
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    info = root.stat()
    if info.st_uid != os.getuid() or not stat.S_ISDIR(info.st_mode):
        raise ValueError("worker_tmp_invalid")
    root.chmod(0o700)
    return root


@contextmanager
def temporary_root(data_dir: Path, docker: MountInspector | None):
    root = temporary_path(data_dir)
    guard = os.open(root / ".worker.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    old_env, old_temp = os.environ.get("TMPDIR"), tempfile.tempdir
    try:
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("worker_already_running") from None
        try:
            mounted = _mounted(docker, root)
        except DockerError:
            mounted = None  # Docker bận lúc khởi động: để rác lại, lần sau dọn.
        if mounted is not None:
            for child in root.iterdir():
                if child.name == ".worker.lock":
                    continue
                if any(path.is_relative_to(child) or child.is_relative_to(path) for path in mounted):
                    continue
                if child.is_dir() and not child.is_symlink():
                    shutil.rmtree(child)
                else:
                    child.unlink(missing_ok=True)
        os.environ["TMPDIR"] = str(root)
        tempfile.tempdir = str(root)
        yield root
    finally:
        tempfile.tempdir = old_temp
        if old_env is None:
            os.environ.pop("TMPDIR", None)
        else:
            os.environ["TMPDIR"] = old_env
        os.close(guard)
