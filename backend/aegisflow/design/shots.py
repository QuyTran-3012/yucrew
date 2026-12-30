"""Đóng gói ảnh theo digest."""

import hashlib
import io
import re
import tarfile
from collections.abc import Mapping
from typing import BinaryIO

from aegisflow.design.errors import DesignRejected

_LIMIT = 8 * 1024 * 1024
_TOTAL = 128 * 1024 * 1024


def pack_shots(images: Mapping[str, bytes]) -> bytes:
    unique = {hashlib.sha256(data).hexdigest(): data for data in images.values()}
    if (
        len(images) > 64
        or len(unique) > 64
        or any(len(data) > _LIMIT for data in unique.values())
        or sum(map(len, unique.values())) > _TOTAL
    ):
        raise DesignRejected("screenshots_too_large")
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for digest, data in sorted(unique.items()):
            info = tarfile.TarInfo(digest + ".png")
            info.size = len(data)
            info.mode = 0o644
            info.mtime = info.uid = info.gid = 0
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


def unpack_shots(data: bytes) -> dict[str, bytes]:
    result: dict[str, bytes] = {}
    total = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tar:
            for entry in tar:
                if (
                    not entry.isfile()
                    or not re.fullmatch(r"[0-9a-f]{64}\.png", entry.name)
                    or entry.name[:-4] in result
                ):
                    raise DesignRejected("screenshots_invalid")
                total += entry.size
                if len(result) >= 64 or entry.size > _LIMIT or total > _TOTAL:
                    raise DesignRejected("screenshots_too_large")
                stream = tar.extractfile(entry)
                if stream is None:
                    raise DesignRejected("screenshots_invalid")
                image = stream.read()
                digest = entry.name[:-4]
                if len(image) != entry.size or hashlib.sha256(image).hexdigest() != digest:
                    raise DesignRejected("screenshots_invalid")
                result[digest] = image
    except DesignRejected:
        raise
    except (tarfile.TarError, OSError, ValueError, OverflowError):
        raise DesignRejected("screenshots_invalid") from None
    return result


def read_shot(handle: BinaryIO, sha256: str) -> bytes | None:
    """Đọc một ảnh và kiểm tra cấu trúc kho ảnh."""
    found = None
    names: set[str] = set()
    total = 0
    try:
        with tarfile.open(fileobj=handle, mode="r:") as tar:
            for entry in tar:
                if (
                    not entry.isfile()
                    or not re.fullmatch(r"[0-9a-f]{64}\.png", entry.name)
                    or entry.name in names
                ):
                    raise DesignRejected("screenshots_invalid")
                names.add(entry.name)
                total += entry.size
                if len(names) > 64 or entry.size > _LIMIT or total > _TOTAL:
                    raise DesignRejected("screenshots_too_large")
                if entry.name == sha256 + ".png":
                    stream = tar.extractfile(entry)
                    if stream is None:
                        raise DesignRejected("screenshots_invalid")
                    found = stream.read(_LIMIT + 1)
                    if (
                        len(found) != entry.size
                        or hashlib.sha256(found).hexdigest() != sha256
                        or not found.startswith(b"\x89PNG\r\n\x1a\n")
                    ):
                        raise DesignRejected("screenshots_invalid")
    except DesignRejected:
        raise
    except (tarfile.TarError, OSError, ValueError, OverflowError):
        raise DesignRejected("screenshots_invalid") from None
    return found
