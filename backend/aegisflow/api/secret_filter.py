"""Nhận diện dấu hiệu secret, chỉ trả tên luật."""

import re

# Ranh giới trái là chữ hoặc số, không phải "_": bắt DB_PASSWORD, bỏ qua "task-…".
_RULES = (
    ("pem_private_key", rb"-----BEGIN (?:[A-Z0-9]+ )?PRIVATE KEY-----"),
    ("aws", rb"(?<![A-Za-z0-9])(?:AKIA|ASIA)[A-Z0-9]{16}"),
    ("github", rb"(?<![A-Za-z0-9])(?:gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{22,})"),
    ("anthropic", rb"(?<![A-Za-z0-9])sk-ant-[A-Za-z0-9_-]{20,}"),
    ("openai", rb"(?<![A-Za-z0-9])sk-(?!ant-)(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}"),
    ("slack", rb"(?<![A-Za-z0-9])xox[baprs]-[A-Za-z0-9-]{20,}"),
    ("jwt", rb"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    (
        "assignment",
        rb"(?i)(?<![A-Za-z0-9])(?:password|secret|token|api_key)\b[\"']?[ \t]*[=:][ \t]*"
        rb"(?:\"[^\"\r\n]{16,}\"|'[^'\r\n]{16,}'|[^\s\"';,]{16,})",
    ),
)
_PATTERNS = tuple((name, re.compile(pattern)) for name, pattern in _RULES)


def find_secrets(data: bytes) -> tuple[str, ...]:
    return tuple(name for name, pattern in _PATTERNS if pattern.search(data) is not None)
