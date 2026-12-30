"""Đọc kết quả cộng đồng như dữ liệu không đáng tin cậy."""

import json
from typing import Literal
from urllib.parse import urlsplit

from aegisflow.context.projection import mask_secrets
from aegisflow.contracts.base import Contract
from aegisflow.skills_import.kinds import _plain

_HOSTS = {
    "hackernews": frozenset({"news.ycombinator.com"}),
    "github": frozenset({"github.com"}),
    "reddit": frozenset({"reddit.com", "www.reddit.com", "old.reddit.com"}),
}


class CommunityPost(Contract):
    source: Literal["hackernews", "github", "reddit"]
    title: str
    date: str | None = None
    points: int | None = None
    comments: int | None = None
    link: str


def _safe(value: str) -> str:
    return _plain(mask_secrets(value.encode()).decode("utf-8", "replace"))


def topic(name: str, repository: str) -> str:
    return _safe(name + " " + repository)[:200]


def _count(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= 1_000_000_000 else None


def parse_posts(raw: bytes) -> tuple[CommunityPost, ...] | None:
    if len(raw) > 1024 * 1024:
        return None
    try:
        report = json.loads(raw)
        groups = report.get("items_by_source") if isinstance(report, dict) else None
        if not isinstance(groups, dict):
            return None
        posts: list[CommunityPost] = []
        for source in ("hackernews", "github", "reddit"):
            items = groups.get(source, [])
            if not isinstance(items, list):
                continue
            for item in items[:1000]:
                if not isinstance(item, dict):
                    continue
                url, title = item.get("url"), item.get("title")
                metadata = item.get("metadata")
                if source == "hackernews" and isinstance(metadata, dict) and metadata.get("hn_url"):
                    url = metadata["hn_url"]
                if not isinstance(url, str) or not isinstance(title, str) or len(url) > 2048:
                    continue
                try:
                    parsed = urlsplit(url)
                    port = parsed.port
                except ValueError:
                    continue
                if (
                    parsed.scheme != "https"
                    or parsed.hostname not in _HOSTS[source]
                    or parsed.username is not None
                    or parsed.password is not None
                    or port not in (None, 443)
                    or any(ord(char) <= 32 or ord(char) == 127 for char in url)
                    or mask_secrets(url.encode()) != url.encode()
                ):
                    continue
                title = _safe(title)
                if not title:
                    continue
                date = item.get("published_at")
                engagement = item.get("engagement")
                engagement = engagement if isinstance(engagement, dict) else {}
                posts.append(
                    CommunityPost(
                        source=source,
                        title=title,
                        date=_safe(date)[:40] or None if isinstance(date, str) else None,
                        points=_count(engagement.get("score" if source == "reddit" else "points")),
                        comments=_count(engagement.get("num_comments" if source == "reddit" else "comments")),
                        link=url,
                    )
                )
                if len(posts) == 8:
                    return tuple(posts)
        return tuple(posts)
    except (ValueError, UnicodeError, RecursionError):
        return None
