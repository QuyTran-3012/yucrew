"""Đọc tar.gz theo luồng, không giải nén ra đĩa."""

import gzip
import hashlib
import io
import re
import tarfile
import unicodedata
import zlib
from collections.abc import Callable
from typing import BinaryIO, cast

from aegisflow.contracts.base import Contract, Sha256
from aegisflow.skills_import.links import ImportFailure

ARCHIVE_LIMIT = 30 * 1024 * 1024
UNPACKED_LIMIT = 60 * 1024 * 1024
FOLDER_LIMIT = 5 * 1024 * 1024


class SourceFile(Contract):
    path: str
    data: bytes


class Unpacked(Contract):
    files: tuple[SourceFile, ...]
    archive: bytes
    digest: Sha256


def _path(name: str) -> tuple[str, ...]:
    parts = tuple(name.rstrip("/").split("/"))
    if (
        not name
        or name.startswith("/")
        or "\\" in name
        or re.match(r"^[A-Za-z]:", name)
        or any(p in ("", ".", "..") for p in parts)
        or any(unicodedata.category(c).startswith("C") for c in name)
    ):
        raise ImportFailure("unsafe_archive")
    return parts


class _LimitedReader:
    def __init__(self, stream: gzip.GzipFile):
        self.stream = stream
        self.limit = UNPACKED_LIMIT
        self.total = 0

    def read(self, size: int = -1) -> bytes:
        data = self.stream.read(min(size if size >= 0 else 65536, 65536))
        self.total += len(data)
        if self.total > self.limit:
            raise ImportFailure("too_large")
        return data


def _canonical(files: tuple[SourceFile, ...]) -> bytes:
    output = io.BytesIO()
    with gzip.GzipFile(fileobj=output, mode="wb", mtime=0, filename="") as gz:
        with tarfile.open(fileobj=gz, mode="w|", format=tarfile.PAX_FORMAT) as tar:
            for file in files:
                info = tarfile.TarInfo(file.path)
                info.size = len(file.data)
                info.mode = 0
                tar.addfile(info, io.BytesIO(file.data))
    return output.getvalue()


def unpack(data: bytes, folder: str = "", *, include: Callable[[str], bool] | None = None) -> Unpacked:
    if len(data) > ARCHIVE_LIMIT:
        raise ImportFailure("too_large")
    wanted = _path(folder) if folder else ()
    files: list[SourceFile] = []
    seen: set[str] = set()
    spelling: dict[str, str] = {}
    root = None
    size = 0
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(data), mode="rb") as gz:
            reader = _LimitedReader(gz)
            with tarfile.open(fileobj=cast(BinaryIO, reader), mode="r|") as tar:
                for count, member in enumerate(tar, 1):
                    if count > 20000:
                        raise ImportFailure("too_large")
                    parts = _path(member.name)
                    if root is None:
                        root = parts[0]
                    if root != parts[0]:
                        raise ImportFailure("unsafe_archive")
                    name = "/".join(parts)
                    if name in seen:
                        raise ImportFailure("unsafe_archive")
                    seen.add(name)
                    for end in range(1, len(parts) + 1):
                        prefix = "/".join(parts[:end])
                        folded = unicodedata.normalize("NFC", prefix).casefold()
                        if folded in spelling and spelling[folded] != prefix:
                            raise ImportFailure("unsafe_archive")
                        spelling[folded] = prefix
                    relative = parts[1:]
                    if relative[: len(wanted)] != wanted:
                        continue
                    kept = relative[len(wanted) :]
                    if kept and include is not None and not include("/".join(kept)):
                        continue
                    if not (member.isfile() or member.isdir()) or member.issparse():
                        raise ImportFailure("unsafe_archive")
                    if member.isdir():
                        continue
                    if not kept:
                        raise ImportFailure("unsafe_archive")
                    size += member.size
                    if size > FOLDER_LIMIT or len(files) >= 200:
                        raise ImportFailure("too_large")
                    source = tar.extractfile(member)
                    if source is None:
                        raise ImportFailure("unsafe_archive")
                    content = source.read(FOLDER_LIMIT + 1)
                    if len(content) != member.size:
                        raise ImportFailure("unsafe_archive")
                    files.append(SourceFile(path="/".join(kept), data=content))
            # Đọc hết để kiểm CRC, trailer và trần dữ liệu cả phần không giữ.
            while reader.read(65536):
                pass
            if reader.total > len(data) * 100:
                raise ImportFailure("too_large")
        if root is None:
            raise ImportFailure("unsafe_archive")
        if not files:
            raise ImportFailure("nothing_found")
        ordered = tuple(sorted(files, key=lambda f: f.path))
        canonical = _canonical(ordered)
        return Unpacked(files=ordered, archive=canonical, digest=hashlib.sha256(canonical).hexdigest())
    except (tarfile.TarError, OSError, EOFError, ValueError, UnicodeError, zlib.error):
        raise ImportFailure("unsafe_archive") from None
