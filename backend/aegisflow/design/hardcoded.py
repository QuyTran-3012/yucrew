"""Tìm màu viết trực tiếp trong dòng mới."""

import ast
import re
from collections.abc import Collection

from aegisflow.contracts.artifacts import HardcodedValue

_EXT = re.compile(r"\.(?:css|scss|less|tsx|jsx|ts|js|vue|svelte|html)$", re.I)
_SCRIPT = re.compile(r"\.(?:tsx|jsx|ts|js|vue|svelte)$", re.I)
_STYLESHEET = re.compile(r"\.(?:css|scss|less)$", re.I)
_COLOR = re.compile(
    r"(?<![\w/#])#[0-9a-fA-F]{3,8}\b|\b(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color)\([^\n)]*\)", re.I
)
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_FRAGMENT = re.compile(r"""(?:href\s*=\s*["']|url\(\s*["']?|/[^\s"'();{}]*)$""", re.I)
# Chuỗi trọn trên một dòng: dấu mở comment nằm trong đó không phải comment.
_TOKEN = re.compile(r""""(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`|/\*|<!--""")
# Khai biến CSS (`--line: #ccc`) chính là đặt token; chỗ dùng phải là `var(--line)`.
_CUSTOM_PROPERTY = re.compile(r"(?:^|[;{])\s*--[\w-]+\s*:[^;{}]*$")
_SELECTOR = re.compile(r"^\s*(?:[\w.*>+~ -]+\s+)?#[0-9a-fA-F]+(?=\s*[,:{])")


def _path(raw: str) -> str:
    raw = raw.split("\t", 1)[0]
    if raw.startswith('"'):
        try:
            raw = ast.literal_eval(raw).encode("latin-1").decode("utf-8")
        except (SyntaxError, ValueError, UnicodeError):
            return ""
    return raw[2:] if raw.startswith("b/") else ""


def _uncomment(content: str, block: str | None) -> tuple[str, str | None]:
    parts = []
    while content:
        if block:
            end = content.find(block)
            if end < 0:
                return "".join(parts), block
            content = content[end + len(block) :]
            block = None
        else:
            mark = next((m for m in _TOKEN.finditer(content) if m.group() in ("/*", "<!--")), None)
            if mark is None:
                parts.append(content)
                break
            block = "*/" if mark.group() == "/*" else "-->"
            parts.append(content[: mark.start()])
            content = content[mark.end() :]
    return "".join(parts), block


def _selector(content: str, previous: str) -> re.Match[str] | None:
    """Dòng chỉ có `#fab,` cũng có thể là giá trị xuống dòng; chưa chắc thì coi là màu."""
    match = _SELECTOR.match(content)
    if match and ("{" in content[match.end() :] or previous.endswith(("}", ";", "{"))):
        return match
    return None


def hardcoded_values(patch: bytes, token_files: Collection[str]) -> tuple[HardcodedValue, ...]:
    results: list[HardcodedValue] = []
    path = previous = ""
    line_number = old_left = new_left = 0
    block: str | None = None
    for line in patch.decode("utf-8", errors="replace").split("\n"):
        line = line.removesuffix("\r")
        if old_left or new_left:
            if line.startswith("\\"):
                continue
            if line.startswith(("+", " ")):
                content, block = _uncomment(line[1:], block)
                sheet = bool(_STYLESHEET.search(path))
                if line.startswith("+") and path not in token_files and _EXT.search(path):
                    if not (_SCRIPT.search(path) and content.lstrip().startswith("//")):
                        selector = _selector(content, previous) if sheet else None
                        for color in _COLOR.finditer(content):
                            value = color.group()
                            if sheet and _CUSTOM_PROPERTY.search(content[: color.start()]):
                                continue
                            if value.startswith("#") and (
                                len(value) not in (4, 5, 7, 9)
                                or _FRAGMENT.search(content[: color.start()])
                                or (selector and selector.start() <= color.start() < selector.end())
                            ):
                                continue
                            results.append(HardcodedValue(file=path, line=line_number, value=value))
                            if len(results) == 50:
                                return tuple(results)
                previous = content.rstrip() or previous
                line_number += 1
                new_left -= 1
            if line.startswith(("-", " ")):
                old_left -= 1
        elif match := _HUNK.match(line):
            old_left = int(match.group(2) or "1")
            line_number = int(match.group(3))
            new_left = int(match.group(4) or "1")
            block, previous = None, ""
        elif line.startswith("+++ "):
            path = _path(line[4:])
    return tuple(results)
