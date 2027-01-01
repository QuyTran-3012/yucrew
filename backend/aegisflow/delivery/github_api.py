"""GitHub API chỉ trả lỗi chứa mã, không chứa nội dung phản hồi."""

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
from pydantic import Field, SecretStr

from aegisflow.contracts.base import Contract
from aegisflow.delivery.transport import Remote

PAGE = 100
SHA = r"^[0-9a-f]{40}$"


class GitHubFailed(ValueError):
    """`retry_after` luôn là số giây phải chờ."""

    def __init__(self, code: str, retry_after: int | None = None):
        self.code = code
        self.retry_after = retry_after
        super().__init__(code)


class RepoInfo(Contract):
    id: int
    default_branch: str
    private: bool
    archived: bool
    can_read: bool
    can_push: bool
    can_open_pr: bool


class PullInfo(Contract):
    number: int
    url: str = Field(pattern=r"^https://github\.com/[A-Za-z0-9_./-]+$")
    state: str
    merged: bool
    draft: bool
    head_sha: str = Field(pattern=SHA)
    head_ref: str
    head_repo_id: int
    base_ref: str
    base_sha: str = Field(pattern=SHA)
    node_id: str | None = None
    merge_commit_sha: str | None = Field(default=None, pattern=SHA)
    merged_at: str | None = None


def _seconds(headers: httpx.Headers) -> int | None:
    """Retry-After là số giây, x-ratelimit-reset là mốc giờ Unix."""
    wait, reset = headers.get("retry-after", ""), headers.get("x-ratelimit-reset", "")
    if wait.isascii() and wait.isdecimal():
        return int(wait)
    if reset.isascii() and reset.isdecimal():
        return max(0, int(reset) - int(time.time()))
    return None


def _pull(data: Any) -> PullInfo:
    merged = data["merged"] if "merged" in data else data["merged_at"] is not None
    return PullInfo.model_validate(
        {
            "number": data["number"],
            "url": data["html_url"],
            "state": data["state"],
            "merged": merged,
            "draft": data["draft"],
            "head_sha": data["head"]["sha"],
            "head_ref": data["head"]["ref"],
            "head_repo_id": data["head"]["repo"]["id"],
            "base_ref": data["base"]["ref"],
            "base_sha": data["base"]["sha"],
            "node_id": data.get("node_id"),
            "merge_commit_sha": data.get("merge_commit_sha"),
            "merged_at": data.get("merged_at"),
        },
        strict=True,
    )


class GitHubClient:
    def __init__(
        self,
        token_path: Path | None,
        *,
        base: str = "https://api.github.com",
        client: httpx.Client | None = None,
    ):
        self._token: SecretStr | None = None
        # None: GitHub không nói, như với token fine-grained.
        self.last_permissions: tuple[str, ...] | None = None
        self.token_path = token_path
        self.before_request: Callable[[], bool] | None = None
        self.base = base.rstrip("/")
        self.client = (
            client
            if client is not None
            else httpx.Client(follow_redirects=False, trust_env=False, timeout=20)
        )

    @classmethod
    def from_token(cls, token: str, *, client: httpx.Client | None = None):
        instance = cls(None, client=client)
        instance._token = SecretStr(token)
        return instance

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        payload: dict[str, Any] | None = None,
        network_read: bool = False,
    ) -> Any:
        if self.before_request is not None and not self.before_request():
            raise GitHubFailed("cancelled")
        try:
            if self._token is not None:
                token = self._token.get_secret_value()
            elif self.token_path is not None:
                token = self.token_path.read_text(encoding="ascii")
            else:
                raise GitHubFailed("auth_failed")
            with self.client.stream(
                method,
                path,
                params=params,
                json=payload,
                headers={
                    "Authorization": f"Bearer {token}",
                    "User-Agent": "aegisflow",
                    "X-GitHub-Api-Version": "2022-11-28",
                    "Accept": "application/vnd.github+json",
                },
                follow_redirects=False,
                timeout=20,
            ) as response:
                content = bytearray()
                for chunk in response.iter_bytes():
                    content.extend(chunk)
                    if len(content) > 2 * 1024 * 1024:
                        raise GitHubFailed("unknown_outcome")
                status = response.status_code
                if not 200 <= status < 300:
                    if status == 401:
                        code = "auth_failed"
                    elif status == 429 or (
                        status == 403
                        and (
                            response.headers.get("x-ratelimit-remaining") == "0"
                            or "retry-after" in response.headers
                        )
                    ):
                        code = "rate_limited"
                    elif status == 403:
                        code = "forbidden"
                    elif status == 404:
                        code = "not_found"
                    elif status == 405:
                        code = "not_mergeable"
                    elif status == 409:
                        code = "head_changed"
                    elif status == 422:
                        code = "already_exists" if b"A pull request already exists" in content else "invalid"
                    elif network_read and status in (502, 503, 504):
                        code = "network_failed"
                    else:
                        code = "unknown_outcome"
                    raise GitHubFailed(code, _seconds(response.headers) if code == "rate_limited" else None)
                scopes = response.headers.get("x-oauth-scopes")
                self.last_permissions = (
                    None
                    if scopes is None
                    else tuple(sorted(item.strip() for item in scopes.split(",") if item.strip()))
                )
                return json.loads(content)
        except GitHubFailed:
            raise
        except httpx.TransportError:
            raise GitHubFailed("network_failed" if network_read else "unknown_outcome") from None
        except (OSError, UnicodeError, httpx.HTTPError, ValueError, TypeError, RecursionError):
            raise GitHubFailed("unknown_outcome") from None

    def repository(self, remote: Remote, *, network_read: bool = False) -> RepoInfo:
        data = self._request(
            "GET", f"{self.base}/repos/{remote.owner}/{remote.name}", network_read=network_read
        )
        try:
            permissions = data["permissions"]
            fields = {
                "id": data["id"],
                "default_branch": data["default_branch"],
                "private": data["private"],
                "archived": data["archived"],
                "can_read": permissions["pull"],
                "can_push": permissions["push"],
                "can_open_pr": permissions["push"] and not data["archived"],
            }
            return RepoInfo.model_validate(fields, strict=True)
        except (ValueError, KeyError, TypeError):
            raise GitHubFailed("unknown_outcome") from None

    def find_pulls(self, remote: Remote, head_branch: str) -> tuple[PullInfo, ...]:
        """PR của chính kho này; tự đếm trang nên không đi theo link máy chủ trả về."""
        repo_id = self.repository(remote).id
        pulls: list[PullInfo] = []
        for page in range(1, 6):
            data = self._request(
                "GET",
                f"{self.base}/repos/{remote.owner}/{remote.name}/pulls",
                params={
                    "state": "all",
                    "head": f"{remote.owner}:{head_branch}",
                    "per_page": str(PAGE),
                    "page": str(page),
                },
            )
            try:
                if not isinstance(data, list):
                    raise ValueError
                for item in data:
                    # Fork đã bị xóa thì head.repo là null.
                    if item["head"]["repo"] is None:
                        continue
                    pull = _pull(item)
                    if pull.head_repo_id == repo_id and pull.head_ref == head_branch:
                        pulls.append(pull)
            except (ValueError, KeyError, TypeError):
                raise GitHubFailed("unknown_outcome") from None
            if len(data) < PAGE:
                return tuple(pulls)
        raise GitHubFailed("unknown_outcome")

    def create_draft(self, remote: Remote, *, title: str, body: str, head: str, base: str) -> PullInfo:
        data = self._request(
            "POST",
            f"{self.base}/repos/{remote.owner}/{remote.name}/pulls",
            payload={"title": title, "body": body, "head": head, "base": base, "draft": True},
        )
        try:
            return _pull(data)
        except (ValueError, KeyError, TypeError):
            raise GitHubFailed("unknown_outcome") from None

    def update_pull(self, remote: Remote, number: int, *, title: str, body: str) -> PullInfo:
        data = self._request(
            "PATCH",
            f"{self.base}/repos/{remote.owner}/{remote.name}/pulls/{number}",
            payload={"title": title, "body": body},
        )
        try:
            return _pull(data)
        except (ValueError, KeyError, TypeError):
            raise GitHubFailed("unknown_outcome") from None

    def get_pull(self, remote: Remote, number: int) -> PullInfo:
        data = self._request("GET", f"{self.base}/repos/{remote.owner}/{remote.name}/pulls/{number}")
        try:
            return _pull(data)
        except (ValueError, KeyError, TypeError):
            raise GitHubFailed("unknown_outcome") from None

    def protection(self, remote: Remote, branch: str):
        from aegisflow.delivery.github_merge import protection

        return protection(self, remote, branch)

    def check_states(self, remote: Remote, sha: str):
        from aegisflow.delivery.github_merge import check_states

        return check_states(self, remote, sha)

    def mark_ready(self, remote: Remote, pull: PullInfo) -> None:
        from aegisflow.delivery.github_merge import mark_ready

        mark_ready(self, remote, pull)

    def squash(self, remote: Remote, number: int, *, head_sha: str, title: str, body: str) -> str:
        from aegisflow.delivery.github_merge import squash

        return squash(self, remote, number, head_sha=head_sha, title=title, body=body)

    def close_pull(self, remote: Remote, number: int) -> PullInfo:
        from aegisflow.delivery.github_merge import close_pull

        return close_pull(self, remote, number)
