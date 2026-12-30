"""Mạng giới hạn host, dung lượng và thời gian; không dùng credential."""

import asyncio
import json
import re
from types import TracebackType
from typing import Any
from urllib.parse import quote

import httpx

from aegisflow.contracts.base import Contract, GitSha
from aegisflow.skills_import.links import ImportFailure, SkillLink

HOSTS = frozenset(("api.github.com", "codeload.github.com", "skills.sh"))
JSON_LIMIT = 2 * 1024 * 1024
ARCHIVE_LIMIT = 30 * 1024 * 1024


class FetchedRepository(Contract):
    commit: GitSha
    archive: bytes
    path: str = ""


def _allowed(url: httpx.URL) -> bool:
    return url.scheme == "https" and url.host in HOSTS and url.port in (None, 443) and not url.userinfo


class Remote:
    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None):
        self.call_seconds = 20.0
        self.deadline: float | None = None
        self._client = httpx.AsyncClient(
            transport=transport,
            trust_env=False,
            follow_redirects=False,
            timeout=20,
            headers={"Accept-Encoding": "identity"},
        )

    async def __aenter__(self) -> "Remote":
        self.deadline = asyncio.get_running_loop().time() + 60
        await self._client.__aenter__()
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        await self._client.__aexit__(exc_type, exc, tb)

    async def _read(self, url: str, limit: int, *, from_link: bool = False, accept: str = "*/*") -> bytes:
        now = asyncio.get_running_loop().time()
        if self.deadline is None:
            self.deadline = now + 60
        seconds = min(self.call_seconds, self.deadline - now)
        if seconds <= 0:
            raise ImportFailure("network_error")
        try:
            async with asyncio.timeout(max(0, seconds)):
                target = httpx.URL(url)
                for redirect in range(3):
                    if not _allowed(target):
                        raise ImportFailure("network_error")
                    # Không mang cookie từ phản hồi trước sang lần gọi sau.
                    self._client.cookies.clear()
                    async with self._client.stream(
                        "GET", target, timeout=seconds, headers={"Accept": accept}
                    ) as response:
                        if response.status_code in (301, 302, 303, 307, 308):
                            location = response.headers.get("location")
                            if redirect == 2 or not location:
                                raise ImportFailure("network_error")
                            target = target.join(location)
                            continue
                        status = response.status_code
                        if status == 429 or (
                            status == 403
                            and (
                                response.headers.get("x-ratelimit-remaining") == "0"
                                or "retry-after" in response.headers
                            )
                        ):
                            raise ImportFailure("rate_limited")
                        if status in (401, 404):
                            raise ImportFailure("private_repository" if from_link else "not_found")
                        if status != 200:
                            raise ImportFailure("network_error")
                        if response.headers.get("content-encoding", "identity").lower() != "identity":
                            raise ImportFailure("network_error")
                        result = bytearray()
                        async for chunk in response.aiter_bytes():
                            if len(result) + len(chunk) > limit:
                                raise ImportFailure("too_large")
                            result.extend(chunk)
                        return bytes(result)
        except (httpx.HTTPError, TimeoutError, ValueError):
            raise ImportFailure("network_error") from None
        raise ImportFailure("network_error")

    async def json(self, url: str, *, from_link: bool = False) -> dict[str, Any]:
        raw = await self._read(url, JSON_LIMIT, from_link=from_link)
        try:
            value = json.loads(raw)
            if not isinstance(value, dict):
                raise ValueError
            return value
        except (ValueError, UnicodeError, RecursionError):
            raise ImportFailure("network_error") from None

    async def archive(self, url: str, *, from_link: bool = False) -> bytes:
        return await self._read(url, ARCHIVE_LIMIT, from_link=from_link)

    async def fetch(self, link: SkillLink, *, from_link: bool = True) -> FetchedRepository:
        base = f"https://api.github.com/repos/{quote(link.owner, safe='')}/{quote(link.repo, safe='')}"
        ref = link.ref
        if ref is None:
            metadata = await self.json(base, from_link=from_link)
            ref = metadata.get("default_branch")
            if not isinstance(ref, str) or not ref:
                raise ImportFailure("network_error")
        remaining = link.path.split("/") if link.path else []
        for attempt in range(4):
            try:
                raw = await self._read(
                    f"{base}/commits/{quote(ref, safe='')}",
                    40,
                    from_link=from_link,
                    accept="application/vnd.github.sha",
                )
                break
            except ImportFailure as exc:
                if (
                    link.ref is None
                    or exc.code not in ("private_repository", "not_found")
                    or not remaining
                    or attempt == 3
                ):
                    raise
                ref += "/" + remaining.pop(0)
        else:
            raise ImportFailure("network_error")
        try:
            commit = raw.decode("ascii")
        except UnicodeError:
            raise ImportFailure("network_error") from None
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise ImportFailure("network_error")
        archive = await self.archive(
            f"https://codeload.github.com/{quote(link.owner, safe='')}/"
            f"{quote(link.repo, safe='')}/tar.gz/{commit}",
            from_link=from_link,
        )
        return FetchedRepository(commit=commit, archive=archive, path="/".join(remaining))
