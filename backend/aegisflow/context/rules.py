"""Kiểm tra phần rule có cấu trúc."""

import re

from aegisflow.context.sources import SourceBundle
from aegisflow.contracts.base import Contract


class RuleLocation(Contract):
    path: str
    line: int


class RuleConflict(Contract):
    key: str
    sources: tuple[RuleLocation, ...]


class RuleInvalid(ValueError):
    def __init__(self, path: str, line: int):
        self.code = "rule_invalid"
        self.path = path
        self.line = line
        super().__init__(f"rule_invalid: {path}:{line}")


def _entries(bundle: SourceBundle) -> list[tuple[str, str, bool, RuleLocation]]:
    entries = []
    for source in sorted(bundle.items, key=lambda item: item.path):
        fence: str | None = None
        parse = False
        block: list[tuple[int, str]] = []
        for line, text in enumerate(source.text.splitlines(), source.start):
            marker = re.match(r"^\s*(`{3,}|~{3,})", text)
            if fence is None:
                if marker:
                    fence = marker.group(1)
                    parse = text.strip() == "```aegisflow"
                    block = []
                continue
            if marker and marker.group(1)[0] == fence[0] and len(marker.group(1)) >= len(fence):
                if parse:
                    for block_line, block_text in block:
                        if not block_text.strip() or block_text.lstrip().startswith("#"):
                            continue
                        match = re.fullmatch(r"\s*([A-Za-z0-9_.-]+)\s*:\s*(\S(?:.*\S)?)\s*", block_text)
                        if match is None:
                            raise RuleInvalid(source.path, block_line)
                        entries.append(
                            (
                                match.group(1),
                                match.group(2),
                                source.required,
                                RuleLocation(path=source.path, line=block_line),
                            )
                        )
                fence = None
                parse = False
                block = []
                continue
            if not parse:
                continue
            block.append((line, text))
    return entries


def find_conflicts(bundle: SourceBundle) -> tuple[RuleConflict, ...]:
    entries = _entries(bundle)
    keys = sorted({key for key, _, required, _ in entries if required})
    return tuple(
        RuleConflict(
            key=key, sources=tuple(location for k, _, required, location in entries if k == key and required)
        )
        for key in keys
        if any(
            left_value != right_value
            for k, left_value, required, left in entries
            if k == key and required
            for other, right_value, needed, right in entries
            if other == key and needed
        )
    )


def excluded_optional(bundle: SourceBundle) -> tuple[str, ...]:
    entries = _entries(bundle)
    required = {(key, value) for key, value, needed, _ in entries if needed}
    return tuple(
        sorted(
            {
                loc.path
                for key, value, needed, loc in entries
                if not needed and any(k == key and v != value for k, v in required)
            }
        )
    )
