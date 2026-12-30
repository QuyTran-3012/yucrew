"""So sánh PNG trong image trình duyệt cô lập."""

from __future__ import annotations

import base64
import json
import struct
import zlib
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from aegisflow.design.browser_image import BrowserImage
from aegisflow.design.errors import DesignRejected
from aegisflow.runtime.docker import Docker, DockerError


@dataclass(frozen=True)
class PixelDiff:
    width: int
    height: int
    different: int
    total: int
    mask: bytes | None
    reason: Literal["size_mismatch", "unreadable"] | None


def _png(data: bytes) -> tuple[int, int]:
    if len(data) > 8 * 1024 * 1024:
        raise DesignRejected("compare_invalid")
    if len(data) < 33 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        return 0, 0
    width, height = struct.unpack(">II", data[16:24])
    if not width or not height or width * height > 40_000_000:
        raise DesignRejected("compare_invalid")
    offset = 8
    seen_data = False
    while offset + 12 <= len(data):
        size = struct.unpack_from(">I", data, offset)[0]
        end = offset + 12 + size
        if end > len(data):
            return 0, 0
        kind = data[offset + 4 : offset + 8]
        if zlib.crc32(data[offset + 4 : end - 4]) != struct.unpack_from(">I", data, end - 4)[0]:
            return 0, 0
        seen_data |= kind == b"IDAT"
        if kind == b"IEND":
            return (width, height) if size == 0 and seen_data and end == len(data) else (0, 0)
        offset = end
    return 0, 0


def compare_pixels(
    docker: Docker, image: BrowserImage, pairs: Mapping[str, tuple[bytes, bytes]]
) -> dict[str, PixelDiff]:
    if len(pairs) > 64:
        raise DesignRejected("ui_matrix_too_large")
    if any(not isinstance(key, str) or not key or len(key) > 500 for key in pairs):
        raise DesignRejected("compare_invalid")
    checked: dict[str, tuple[bytes, bytes, int, int]] = {}
    result: dict[str, PixelDiff] = {}
    for key, (left, right) in pairs.items():
        try:
            aw, ah = _png(left)
            bw, bh = _png(right)
        except (TypeError, ValueError, struct.error):
            raise DesignRejected("compare_invalid") from None
        if not aw or not ah or not bw or not bh:
            result[key] = PixelDiff(0, 0, 0, 0, None, "unreadable")
            continue
        if (aw, ah) != (bw, bh):
            result[key] = PixelDiff(aw, ah, 0, 0, None, "size_mismatch")
        else:
            checked[key] = (left, right, aw, ah)
    if checked:
        payload = {
            "pairs": [
                {"key": key, "a": base64.b64encode(a).decode(), "b": base64.b64encode(b).decode()}
                for key, (a, b, _, _) in checked.items()
            ]
        }
        try:
            run = docker.run(
                "run",
                "--rm",
                "--pull",
                "never",
                "--interactive",
                *docker.labels(role="browser-compare"),
                "--network",
                "none",
                "--read-only",
                "--user",
                "10001:10001",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--tmpfs",
                "/tmp:rw,nosuid,nodev",
                "--entrypoint",
                "/usr/local/bin/node",
                image.id,
                "/opt/browser/compare.cjs",
                stdin=json.dumps(payload, separators=(",", ":")).encode(),
                timeout=120,
            )
            raw = json.loads(run.stdout)
        except (DockerError, ValueError, TypeError):
            raise DesignRejected("compare_invalid") from None
        if not isinstance(raw, dict) or set(raw) != set(checked):
            raise DesignRejected("compare_invalid")
        for key, entry in raw.items():
            width, height = checked[key][2:]
            if (
                not isinstance(entry, dict)
                or entry.get("mismatch")
                or entry.get("width") != width
                or entry.get("height") != height
                or entry.get("total") != width * height
                or type(entry.get("different")) is not int
                or not 0 <= entry["different"] <= width * height
                or not isinstance(entry.get("mask"), str)
            ):
                raise DesignRejected("compare_invalid")
            try:
                mask = base64.b64decode(entry["mask"], validate=True)
            except ValueError:
                raise DesignRejected("compare_invalid") from None
            result[key] = PixelDiff(width, height, entry["different"], width * height, mask, None)
    return result


def within(diff: PixelDiff, limit_ppm: int) -> bool:
    return diff.reason is None and limit_ppm >= 0 and diff.different * 1_000_000 <= limit_ppm * diff.total
