"""Phân tích link, không truy cập mạng hay hệ thống tệp."""

import re
import unicodedata
from urllib.parse import unquote, urlsplit

from aegisflow.contracts.base import Contract


class ImportFailure(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class SkillLink(Contract):
    owner: str
    repo: str
    ref: str | None
    path: str


def parse_link(url: str) -> SkillLink:
    try:
        parsed = urlsplit(url)
        if (
            len(url) > 2048
            or any(unicodedata.category(c).startswith("C") or c.isspace() for c in url)
            or parsed.scheme != "https"
            or parsed.netloc not in ("github.com", "skills.sh")
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError
        parts = tuple(unquote(p, errors="strict") for p in parsed.path.strip("/").split("/"))
        if any(
            p in ("", ".", "..") or any(c in "/\\" or unicodedata.category(c).startswith("C") for c in p)
            for p in parts
        ):
            raise ValueError
        if len(parts) < 2 or not re.fullmatch(r"[A-Za-z0-9-]+", parts[0]):
            raise ValueError
        repo = parts[1].removesuffix(".git")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", repo) or repo in (".", ".."):
            raise ValueError
        ref = None
        path = ""
        if parsed.netloc == "skills.sh":
            if len(parts) != 3:
                raise ValueError
            path = parts[2]
        elif len(parts) != 2:
            if len(parts) < 4 or parts[2] not in ("tree", "blob"):
                raise ValueError
            ref = parts[3]
            tail = parts[4:]
            if parts[2] == "blob":
                if not tail or tail[-1] != "SKILL.md":
                    raise ValueError
                tail = tail[:-1]
            path = "/".join(tail)
        return SkillLink(owner=parts[0], repo=repo, ref=ref, path=path)
    except (ValueError, UnicodeError):
        raise ImportFailure("link_not_supported") from None
