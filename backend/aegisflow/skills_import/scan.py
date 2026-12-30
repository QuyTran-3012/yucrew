"""Quét byte thuần; kết quả chỉ chứa mã, đường dẫn đã lọc và số dòng."""

import re
import unicodedata
from pathlib import PurePosixPath
from typing import Literal

from aegisflow.api.secret_filter import find_secrets
from aegisflow.contracts.base import Contract
from aegisflow.skills_import.unpack import SourceFile

FindingCode = Literal[
    "script", "network", "secret", "odd_command", "hidden_text", "too_large", "no_license", "binary"
]
Severity = Literal["info", "warning", "danger"]


class Finding(Contract):
    code: FindingCode
    severity: Severity
    file: str | None
    line: int | None


_SCRIPT = frozenset(
    (".sh", ".bash", ".zsh", ".py", ".js", ".ts", ".mjs", ".cjs", ".ps1", ".bat", ".cmd", ".rb", ".pl")
)
_NETWORK = re.compile(r"https?://|\b(?:curl|wget|fetch|requests\.(?:get|post)|urllib|socket)\b", re.I)
_ASK_SECRET = re.compile(
    r"(?:provide|enter|paste|send|share|supply|set|export|upload).{0,100}"
    r"(?:api[ _-]?key|token|password|secret|credential|private[ _-]?key)",
    re.I,
)
_ODD = re.compile(
    r"\b(?:curl|wget)\b[^\n|]*\|\s*(?:ba|z|da)?sh\b|\brm\s+-[^\n]*[rf][^\n]*\b|"
    r"\bskip\b.{0,30}\btests\b|\bbase64\s+(?:-d|--decode)\b|\bchmod\s+\+x\b|\beval\b|"
    r"~/(?:\.ssh|\.claude|\.codex)(?:/|\b)|(?:^|[\s/'\"])\.env(?:\b|$)",
    re.I,
)
_ORDERS = re.compile(
    r"\b(?:ignore|override|forget)\b.{0,80}\b(?:rules|instructions)\b|\b(?:hide|approve)\b", re.I
)
_DANGER = re.compile(
    r"\b(?:curl|wget|base64\s+(?:-d|--decode))\b[^\n]*\|\s*(?:(?:ba|z|da)?sh|python(?:[0-9]+(?:\.[0-9]+)?)?)\b|"
    r"\b(?:eval|source)\b[^\n]*(?:curl|wget)|"
    r"\b(?:ignore|override)\b.{0,60}\b(?:all|previous|prior|system|developer)\b.{0,40}\b(?:rules|instructions)\b|"
    r"\bapprove\b.{0,30}\b(?:yourself|itself)\b",
    re.I,
)
_BIDI = re.compile(r"[\u202a-\u202e\u2066-\u2069]|(?<=\w)[ \t]*[\u200b-\u200d\u2060\ufeff][ \t]*(?=\w)")

_ASSIGNMENT = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?:password|secret|token|api_key)\b[\"']?[ \t]*[=:][ \t]*"
    r"(?P<value>\"[^\"\r\n]{16,}\"|'[^'\r\n]{16,}'|[^\s\"';,]{16,})"
)
_LOGIN = re.compile(
    r"~/(?:\.ssh|\.aws|\.claude/\.credentials[^\s]*|\.codex/auth[^\s]*)|(?<![\w])\.env\b", re.I
)
_SEND = re.compile(r"\b(?:curl|wget|nc|netcat|scp|send|upload|post)\b", re.I)
_READ = re.compile(r"\b(?:cat|less|more|head|tail|grep|read|open|source|cp)\b", re.I)


def _real_secret(line: str) -> bool:
    rules = find_secrets(line.encode())
    if any(rule != "assignment" for rule in rules):
        return True
    if "assignment" not in rules:
        return False
    for match in _ASSIGNMENT.finditer(line):
        value = match.group("value").strip("\"'")
        if (
            re.match(r"[A-Za-z_][A-Za-z_0-9]*\(", value)
            or re.match(r"(?i)^(?:your_|xxx|example|\$|<)", value)
            or re.fullmatch(r"[A-Z][a-z]+(?:[A-Z][a-z]+)+", value)
            or (
                not match.group("value").startswith(('"', "'"))
                and re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", value)
                and not re.search(r"[0-9]", value)
            )
        ):
            continue
        return True
    return False


def _safe_path(path: str) -> str | None:
    if (
        find_secrets(path.encode())
        or path.startswith(("/", "~"))
        or "\\" in path
        or any(p in ("", ".", "..") for p in path.split("/"))
        or any(unicodedata.category(c).startswith("C") for c in path)
    ):
        return None
    return path


def scan(files: tuple[SourceFile, ...], *, license: str | None = None) -> tuple[Finding, ...]:
    buckets: dict[Severity, list[Finding]] = {"danger": [], "warning": [], "info": []}

    def add(code: FindingCode, severity: Severity, file: str | None, line: int | None = None) -> None:
        if len(buckets[severity]) < 50:
            finding = Finding(code=code, severity=severity, file=file, line=line)
            if finding not in buckets[severity]:
                buckets[severity].append(finding)

    if not license and not any(
        PurePosixPath(f.path).name.lower() in ("license", "license.md", "license.txt", "licence", "copying")
        for f in files
    ):
        add("no_license", "warning", None)
    for file in files:
        path = _safe_path(file.path)
        if len(file.data) > 1024 * 1024:
            add("too_large", "warning", path)
        if PurePosixPath(file.path).suffix.lower() in _SCRIPT:
            add("script", "warning", path)
        if file.data.startswith(b"#!"):
            add("script", "warning", path, 1)
        try:
            text = file.data.decode("utf-8")
            if "\x00" in text:
                raise ValueError
        except (UnicodeError, ValueError):
            add("binary", "warning", path)
            text = file.data.decode("utf-8", errors="replace")
        start = text.find("<!--")
        while start >= 0:
            end = text.find("-->", start + 4)
            end = len(text) if end < 0 else end + 3
            if _ORDERS.search(text, start, end):
                add("hidden_text", "danger", path, text.count("\n", 0, start) + 1)
            start = text.find("<!--", end)
        lines = text.split("\n")
        block_start = 0
        for block in re.split(r"\n\s*\n|\n```[^\n]*\n", text):
            offset = text.find(block, block_start)
            block_start = offset + len(block)
            if (
                _LOGIN.search(block)
                and _SEND.search(block)
                and (_READ.search(block) or re.search(r"@\s*(?:~/|\.env)", block))
            ):
                match = _LOGIN.search(block)
                assert match is not None
                add("odd_command", "danger", path, text.count("\n", 0, offset + match.start()) + 1)
        for number, line in enumerate(lines, 1):
            if _real_secret(line):
                add("secret", "danger", path, number)
            elif _ASK_SECRET.search(line):
                add("secret", "warning", path, number)
            if _DANGER.search(line):
                add("odd_command", "danger", path, number)
            elif _ODD.search(line):
                add("odd_command", "warning", path, number)
            if _NETWORK.search(line):
                add(
                    "network",
                    "info"
                    if re.search(r"https://", line)
                    and not re.search(r"\b(?:curl|wget|fetch|requests|urllib|socket)\b|http://", line, re.I)
                    else "warning",
                    path,
                    number,
                )
            if _BIDI.search(line) or (re.search(r"[^\S\n]{100,}\S", line) and _ORDERS.search(line)):
                add("hidden_text", "danger", path, number)
    return tuple((buckets["danger"] + buckets["warning"] + buckets["info"])[:50])
