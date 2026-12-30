"""Lọc nhật ký hệ thống trước khi trả về giao diện."""

import re
import unicodedata

from aegisflow.context.projection import mask_secrets

_ESCAPE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[ -/]*[@-~])")
_MAX_BYTES = 512 * 1024
_MAX_LINES = 1000


def mask_system_logs(raw: bytes) -> tuple[tuple[str, ...], bool]:
    decoded = raw.decode("utf-8", "replace")
    decoded = _ESCAPE.sub("", decoded)
    decoded = "".join(c for c in decoded if c == "\n" or not unicodedata.category(c).startswith("C"))
    masked = mask_secrets(decoded.encode()).decode("utf-8", "replace")
    source = masked.splitlines()
    selected: list[str] = []
    used = 0
    cut = len(source) > _MAX_LINES
    for line in source[:_MAX_LINES]:
        encoded = line.encode()
        available = _MAX_BYTES - used - bool(selected)
        if len(encoded) > available:
            selected.append(encoded[: max(0, available)].decode("utf-8", "ignore"))
            cut = True
            break
        selected.append(line)
        used += len(encoded) + (1 if len(selected) > 1 else 0)
    return tuple(selected), cut
