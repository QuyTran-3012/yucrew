"""Luật URL và nhánh repository."""

import re

_URL = re.compile(
    r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
    r"([a-z0-9](?:[a-z0-9-]{0,37}[a-z0-9])?)/([a-z0-9_-][a-z0-9._-]{0,99})",
    re.IGNORECASE | re.ASCII,
)


def normalize_url(value: str) -> str | None:
    if len(value) > 512 or not value.isascii() or re.search(r"[\s\x00-\x1f\x7f%\\?#]", value):
        return None
    match = _URL.fullmatch(value)
    if not match:
        return None
    owner, repo = match.groups()
    owner, repo = owner.lower(), re.sub(r"\.git$", "", repo, flags=re.IGNORECASE).lower()
    if not repo or ".." in repo or "--" in owner or repo == ".":
        return None
    return f"https://github.com/{owner}/{repo}"


def valid_branch(value: str) -> bool:
    return bool(re.fullmatch(r"[a-z0-9][a-z0-9/_-]{0,99}", value, re.IGNORECASE | re.ASCII))
