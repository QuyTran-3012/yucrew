"""Đóng gói và kiểm tra cây workspace qua volume."""

import hashlib
import json
import os
import shutil
import stat
import tarfile
from collections import deque
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import IO, Any, cast
from uuid import uuid4

from aegisflow.runtime.docker import Docker, DockerError, stream
from aegisflow.runtime.sandbox import Grant, Snapshot, ensure_image

MAX_DEPTH = 100


# Tự ghi header cho mọi loại inode: GNU tar bỏ socket nên không đủ để kiểm cây.
# Chỉ mở file thường với O_NOFOLLOW; link luôn được gửi dưới dạng metadata.
_EXPORT_TREE = """
import os, stat, sys, tarfile

def entries(directory, prefix):
    with os.scandir(directory) as children:
        for child in children:
            yield child.path, prefix + "/" + child.name

pending = [iter((("/workspace", "."),))]
with tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as archive:
    while pending:
        try:
            path, name = next(pending[-1])
        except StopIteration:
            pending.pop()
            continue
        info = os.lstat(path)
        member = tarfile.TarInfo(name)
        member.mode = stat.S_IMODE(info.st_mode)
        if stat.S_ISDIR(info.st_mode):
            member.type = tarfile.DIRTYPE
            archive.addfile(member)
            pending.append(entries(path, name))
        elif stat.S_ISREG(info.st_mode):
            member.size = info.st_size
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as content:
                archive.addfile(member, content)
        elif stat.S_ISLNK(info.st_mode):
            member.type = tarfile.SYMTYPE
            member.linkname = os.readlink(path)
            archive.addfile(member)
        else:
            member.type = b"s"
            archive.addfile(member)
"""


class TreeRejected(Exception):
    def __init__(self, code: str, path: str | None = None):
        self.code = code
        self.path = path
        super().__init__(code)


def _digest(records: list[tuple[str, str, int, str]]) -> str:
    digest = hashlib.sha256()
    for record in sorted(records):
        digest.update(json.dumps(record, ensure_ascii=True, separators=(",", ":")).encode() + b"\n")
    return digest.hexdigest()


def _name(name: str) -> str:
    try:
        encoded = name.encode("utf-8")
    except UnicodeEncodeError:
        raise TreeRejected("path") from None
    path = PurePosixPath(name)
    if not name or name.startswith("/") or any(part in ("..", ".") for part in name.split("/")):
        raise TreeRejected("path")
    if len(encoded) > 4096 or len(path.parts) > MAX_DEPTH:
        raise TreeRejected("path")
    return str(path)


def validate_links(links: Mapping[str, str | None], *, names: tuple[str, ...] | None = None) -> None:
    """Phân giải bằng tên thuần; tuyệt đối không hỏi filesystem về đích link."""
    for name in links if names is None else names:
        pending = deque(PurePosixPath(name).parts)
        resolved: list[str] = []
        hops = 0
        while pending:
            part = pending.popleft()
            if part in ("", "."):
                continue
            if part == "..":
                if not resolved:
                    raise TreeRejected("link", name)
                resolved.pop()
                continue
            resolved.append(part)
            key = "/".join(resolved)
            if key in links:
                hops += 1
                value = links[key]
                if hops > MAX_DEPTH or not value or value.startswith("/") or "\x00" in value:
                    raise TreeRejected("link", name)
                resolved.pop()
                pending.extendleft(reversed(value.split("/")))


def _volume(docker: Docker, grant: Grant) -> str:
    if grant.install_id != docker.install_id:
        raise DockerError("docker_failed")
    name = "tree-" + uuid4().hex
    docker.run("volume", "create", *docker.labels(role="snapshot", attempt=grant.attempt_id), name)
    if name not in docker.owned("volume", role="snapshot"):
        raise DockerError("docker_failed")
    return name


@contextmanager
def _helper(
    docker: Docker,
    volumes: tuple[tuple[str, str, bool], ...],
    command: tuple[str, ...],
    *,
    stdin: bool = False,
    stdout: bool = False,
    root: bool = False,
    timeout: float = 600,
    image: str | None = None,
) -> Iterator[IO[Any] | None]:
    """Chạy helper có tên để có thể dọn cả khi client bị ngắt."""
    if any(volume not in docker.owned("volume") for volume, _, _ in volumes):
        raise DockerError("docker_failed")
    image = image or ensure_image(docker)
    name = "tree-helper-" + uuid4().hex
    mounts = tuple(
        value
        for volume, destination, readonly in volumes
        for value in (
            "--mount",
            f"type=volume,src={volume},dst={destination}" + (",readonly" if readonly else ""),
        )
    )
    args = (
        "create",
        "--name",
        name,
        *(("-i",) if stdin else ()),
        *docker.labels(role="tree-helper"),
        "--read-only",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,size=67108864,mode=1777",
        "--cap-drop",
        "ALL",
        *(("--cap-add", "DAC_READ_SEARCH") if root else ()),
        "--security-opt",
        "no-new-privileges",
        "--user",
        "0:0" if root else "10001:10001",
        "--memory",
        "1g",
        "--memory-swap",
        "1g",
        "--pids-limit",
        "64",
        "--network",
        "none",
        *mounts,
        "--entrypoint",
        command[0],
        image,
        *command[1:],
    )
    try:
        # Tạo xong mới nối pipe: client bị ngắt giữa chừng thì container đã có để dọn.
        docker.run(*args)
        with stream(
            ("start", "-ai" if stdin else "-a", name),
            stdin=True if stdin else None,
            stdout=True if stdout else None,
            timeout=timeout,
        ) as pipe:
            yield pipe
    finally:
        docker.run("rm", "-f", name, check=False)


class _DigestReader:
    def __init__(self, content: IO[bytes], expected: os.stat_result):
        self.content = content
        self.expected = expected
        self.digest = hashlib.sha256()
        self.size = 0

    def read(self, size: int = -1) -> bytes:
        data = self.content.read(size)
        self.size += len(data)
        if self.size > self.expected.st_size:
            raise TreeRejected("changed")
        if size > 0 and len(data) < min(size, self.expected.st_size - self.size + len(data)):
            raise TreeRejected("changed")
        self.digest.update(data)
        return data

    def verify(self) -> None:
        current = os.fstat(self.content.fileno())
        if (
            current.st_dev,
            current.st_ino,
            stat.S_IFMT(current.st_mode),
            current.st_size,
        ) != (
            self.expected.st_dev,
            self.expected.st_ino,
            stat.S_IFMT(self.expected.st_mode),
            self.expected.st_size,
        ) or self.size != self.expected.st_size:
            raise TreeRejected("changed")


def _open_regular(path: Path, info: os.stat_result) -> _DigestReader:
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise TreeRejected("changed") from None
    try:
        content = os.fdopen(descriptor, "rb")
    except OSError:
        os.close(descriptor)
        raise TreeRejected("changed") from None
    current = os.fstat(content.fileno())
    if (current.st_dev, current.st_ino, stat.S_IFMT(current.st_mode)) != (
        info.st_dev,
        info.st_ino,
        stat.S_IFMT(info.st_mode),
    ):
        content.close()
        raise TreeRejected("changed")
    return _DigestReader(content, info)


def import_tree(
    docker: Docker, source: Path, grant: Grant, *, timeout: float = 600, image: str | None = None
) -> Snapshot:
    root = source.resolve(strict=True)
    if not root.is_dir():
        raise TreeRejected("type")
    records: list[tuple[str, str, int, str]] = []
    volume = _volume(docker, grant)
    links: dict[str, str] = {}
    try:
        command = ("tar", "--hard-dereference", "-xf", "-", "-C", "/workspace")
        with _helper(
            docker, ((volume, "/workspace", False),), command, stdin=True, timeout=timeout, image=image
        ) as pipe:
            assert pipe is not None
            tar = tarfile.open(fileobj=pipe, mode="w|")
            try:

                def visit(directory: Path) -> None:
                    try:
                        entries = sorted(directory.iterdir(), key=lambda item: item.name)
                    except OSError:
                        raise TreeRejected("changed") from None
                    for entry in entries:
                        name = _name(entry.relative_to(root).as_posix())
                        if entry.name == ".git":
                            raise TreeRejected("git")
                        info = entry.lstat()
                        if info.st_mode & (stat.S_ISUID | stat.S_ISGID):
                            raise TreeRejected("mode")
                        member = tarfile.TarInfo(name)
                        if stat.S_ISDIR(info.st_mode):
                            member.mode = 0o755
                            member.type = tarfile.DIRTYPE
                            tar.addfile(member)
                            records.append((name, "dir", 0, ""))
                            visit(entry)
                        elif stat.S_ISREG(info.st_mode):
                            executable = bool(info.st_mode & stat.S_IXUSR)
                            member.mode = 0o755 if executable else 0o644
                            member.size = info.st_size
                            content = _open_regular(entry, info)
                            try:
                                tar.addfile(member, content)
                                content.verify()
                            finally:
                                content.content.close()
                            records.append((name, "file", int(executable), content.digest.hexdigest()))
                        elif stat.S_ISLNK(info.st_mode):
                            target = os.readlink(entry)
                            validate_links({name: target})
                            links[name] = target
                            member.mode = 0o755
                            member.type = tarfile.SYMTYPE
                            member.linkname = target
                            tar.addfile(member)
                            records.append((name, "link", 0, target))
                        else:
                            raise TreeRejected("type")

                visit(root)
                validate_links(links)
            except BaseException:
                tar_object = cast(Any, tar)
                if hasattr(tar_object.fileobj, "closed"):
                    tar_object.fileobj.closed = True
                tar_object.closed = True
                tar_object.fileobj = None
                raise
            else:
                tar.close()
    except BaseException:
        if volume in docker.owned("volume"):
            docker.run("volume", "rm", volume, check=False)
        raise
    return Snapshot(volume=volume, tree_digest=_digest(records))


def copy_snapshot(docker: Docker, snapshot: Snapshot, grant: Grant) -> Snapshot:
    volume = _volume(docker, grant)
    try:
        command = ("cp", "-a", "/source/.", "/workspace/")
        with _helper(
            docker,
            ((snapshot.volume, "/source", True), (volume, "/workspace", False)),
            command,
            stdout=True,
        ):
            pass
    except BaseException:
        if volume in docker.owned("volume"):
            docker.run("volume", "rm", volume, check=False)
        raise
    return snapshot.model_copy(update={"volume": volume})


def export_tree(
    docker: Docker,
    snapshot: Snapshot,
    target: Path,
    *,
    max_bytes: int,
    max_files: int,
    timeout: float = 600,
    links: dict[str, str] | None = None,
) -> str:
    if target.is_symlink() or not target.is_dir() or any(target.iterdir()):
        raise TreeRejected("target")
    records: list[tuple[str, str, int, str]] = []
    exported_links: dict[str, str] = {}
    explicit: set[str] = set()
    kinds: dict[str, bool] = {}  # tên -> là thư mục; gồm cả thư mục cha suy ra
    total = 0
    try:
        command = ("python", "-I", "-c", _EXPORT_TREE)
        with _helper(
            docker,
            ((snapshot.volume, "/workspace", True),),
            command,
            stdout=True,
            root=True,
            timeout=timeout,
        ) as pipe:
            assert pipe is not None
            with tarfile.open(fileobj=pipe, mode="r|") as tar:
                for member in tar:
                    raw = member.name
                    if member.mode & (stat.S_ISUID | stat.S_ISGID):
                        raise TreeRejected("mode", raw)
                    if raw in (".", "./") and member.isdir():
                        continue
                    try:
                        name = _name(raw[2:] if raw.startswith("./") else raw.rstrip("/"))
                    except TreeRejected as error:
                        raise TreeRejected(error.code, raw) from None
                    if not (member.isdir() or member.isfile() or member.issym()):
                        raise TreeRejected("type", name)
                    parents = [str(parent) for parent in PurePosixPath(name).parents][:-1]
                    if (
                        name in explicit
                        or any(kinds.get(parent) is False for parent in parents)
                        or (name in kinds and not member.isdir())
                    ):
                        raise TreeRejected("path", name)
                    explicit.add(name)
                    kinds.update(dict.fromkeys(parents, True))
                    kinds[name] = member.isdir()
                    total += member.size + (
                        len(member.linkname.encode("utf-8", "surrogatepass")) if member.issym() else 0
                    )
                    if member.size < 0 or total > max_bytes or len(kinds) > max_files:
                        raise TreeRejected("limit", name)
                    if member.issym():
                        exported_links[name] = member.linkname
                        records.append((name, "link", 0, member.linkname))
                        continue
                    destination = target / name
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    if member.isdir():
                        destination.mkdir(exist_ok=True)
                        destination.chmod(0o755)
                        records.append((name, "dir", 0, ""))
                    else:
                        data = tar.extractfile(member)
                        if data is None:
                            raise TreeRejected("type")
                        digest = hashlib.sha256()
                        executable = bool(member.mode & stat.S_IXUSR)
                        with destination.open("xb") as output:
                            while chunk := data.read(65536):
                                output.write(chunk)
                                digest.update(chunk)
                        destination.chmod(0o755 if executable else 0o644)
                        records.append((name, "file", int(executable), digest.hexdigest()))
        if links is None:
            validate_links(exported_links)
            for name, link in exported_links.items():
                destination = target / name
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.symlink_to(link)
        else:
            links.update(exported_links)
    except BaseException:
        for child in target.iterdir():
            if not child.is_symlink() and child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
        raise
    return _digest(records)
