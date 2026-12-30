"""Các thao tác GitHub cần cho merge."""

import re
from typing import Any, Literal
from urllib.parse import quote

from aegisflow.delivery.github_api import PAGE, SHA, GitHubClient, GitHubFailed, PullInfo, _pull
from aegisflow.delivery.protection import Protection
from aegisflow.delivery.transport import Remote

State = Literal["success", "pending", "failure"]


def _repo(client: GitHubClient, remote: Remote) -> str:
    return f"{client.base}/repos/{remote.owner}/{remote.name}"


def _pages(client: GitHubClient, url: str, key: str | None = None) -> list[Any]:
    result: list[Any] = []
    for page in range(1, 11):
        data = client._request("GET", url, params={"per_page": str(PAGE), "page": str(page)})
        items = data if key is None else data[key]
        if not isinstance(items, list):
            raise ValueError
        result.extend(items)
        if len(items) < PAGE:
            return result
    raise GitHubFailed("unknown_outcome")


def protection(client: GitHubClient, remote: Remote, branch: str) -> Protection:
    root = _repo(client, remote)
    required: set[str] = set()
    strict = False
    bypass_strict = False
    queue = False
    try:
        hidden = False
        try:
            rules = _pages(client, f"{root}/rules/branches/{quote(branch, safe='')}")
        except GitHubFailed as exc:
            # Gói GitHub không có tính năng này cũng trả 403.
            if exc.code not in ("forbidden", "not_found"):
                raise
            rules, hidden = [], True
        bypass: dict[int, bool] = {}
        for rule in rules:
            if rule["type"] == "merge_queue":
                queue = True
            if rule["type"] != "required_status_checks":
                continue
            rid = rule["ruleset_id"]
            if rid not in bypass:
                data = client._request("GET", f"{root}/rulesets/{rid}", params={"includes_parents": "true"})
                bypass[rid] = data.get("current_user_can_bypass") != "never"
            params = rule["parameters"]
            names = {item["context"] for item in params["required_status_checks"]}
            if not all(isinstance(name, str) for name in names) or not isinstance(
                params["strict_required_status_checks_policy"], bool
            ):
                raise ValueError
            source_strict = bool(names) and params["strict_required_status_checks_policy"]
            if bypass[rid]:
                bypass_strict |= source_strict
            else:
                required.update(names)
                strict |= source_strict
        try:
            classic = client._request("GET", f"{root}/branches/{quote(branch, safe='')}/protection")
        except GitHubFailed as exc:
            if exc.code not in ("forbidden", "not_found"):
                raise
            hidden |= exc.code == "forbidden"
            classic = None
        if classic is not None:
            checks = classic["required_status_checks"]
            if checks is not None:
                names = set(checks["contexts"]) | {item["context"] for item in checks.get("checks", [])}
                if not all(isinstance(name, str) for name in names) or not isinstance(checks["strict"], bool):
                    raise ValueError
                source_strict = bool(names) and checks["strict"]
                enabled = classic["enforce_admins"]["enabled"]
                if not isinstance(enabled, bool):
                    raise ValueError
                if enabled:
                    required.update(names)
                    strict |= source_strict
                else:
                    bypass_strict |= source_strict
        return Protection(
            required=tuple(sorted(required)),
            strict=strict,
            bypassable=bypass_strict and not strict,
            merge_queue=queue,
            readable=strict or not hidden,
        )
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, GitHubFailed):
            raise
        raise GitHubFailed("unknown_outcome") from None


def check_states(client: GitHubClient, remote: Remote, sha: str) -> dict[str, State]:
    root = f"{_repo(client, remote)}/commits/{quote(sha, safe='')}"
    try:
        runs = _pages(client, f"{root}/check-runs", "check_runs")
        statuses = _pages(client, f"{root}/status", "statuses")
        latest: dict[str, tuple[tuple[str, int], State]] = {}
        for run in runs:
            name, ident, started = run["name"], run["id"], run["started_at"]
            if (
                not isinstance(name, str)
                or type(ident) is not int
                or (started is not None and not isinstance(started, str))
            ):
                raise ValueError
            status = run["status"]
            state: State = (
                "pending"
                if status != "completed"
                else "success"
                if run["conclusion"] in ("success", "neutral", "skipped")
                else "failure"
            )
            # Lượt đang xếp hàng chưa có giờ bắt đầu: nó mới nhất, không được để kết quả cũ thắng.
            rank = (started or "~", ident)
            if name not in latest or rank > latest[name][0]:
                latest[name] = (rank, state)
        result: dict[str, State] = {name: item[1] for name, item in latest.items()}
        seen: set[str] = set()
        order = {"success": 0, "pending": 1, "failure": 2}
        for status in statuses:
            name, value = status["context"], status["state"]
            if not isinstance(name, str) or value not in ("success", "pending", "failure", "error"):
                raise ValueError
            if name in seen:
                continue
            seen.add(name)
            state: State = "success" if value == "success" else "pending" if value == "pending" else "failure"
            if name not in result or order[state] > order[result[name]]:
                result[name] = state
        return result
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, GitHubFailed):
            raise
        raise GitHubFailed("unknown_outcome") from None


def mark_ready(client: GitHubClient, remote: Remote, pull: PullInfo) -> None:
    if not pull.node_id:
        raise GitHubFailed("unknown_outcome")
    data = client._request(
        "POST",
        f"{client.base}/graphql",
        payload={
            "query": (
                "mutation($id: ID!) { markPullRequestReadyForReview(input: {pullRequestId: $id}) "
                "{ pullRequest { id } } }"
            ),
            "variables": {"id": pull.node_id},
        },
    )
    try:
        if (
            data.get("errors")
            or data["data"]["markPullRequestReadyForReview"]["pullRequest"]["id"] != pull.node_id
        ):
            raise ValueError
    except (KeyError, TypeError, ValueError, AttributeError):
        raise GitHubFailed("unknown_outcome") from None


def squash(client: GitHubClient, remote: Remote, number: int, *, head_sha: str, title: str, body: str) -> str:
    try:
        data = client._request(
            "PUT",
            f"{_repo(client, remote)}/pulls/{number}/merge",
            payload={
                "sha": head_sha,
                "merge_method": "squash",
                "commit_title": title,
                "commit_message": body,
            },
        )
    except GitHubFailed as exc:
        if exc.code == "already_exists":
            raise GitHubFailed("invalid") from None
        raise
    try:
        if (
            data["merged"] is not True
            or not isinstance(data["sha"], str)
            or not re.fullmatch(SHA, data["sha"])
        ):
            raise ValueError
        return data["sha"]
    except (KeyError, TypeError, ValueError):
        raise GitHubFailed("unknown_outcome") from None


def close_pull(client: GitHubClient, remote: Remote, number: int) -> PullInfo:
    data = client._request("PATCH", f"{_repo(client, remote)}/pulls/{number}", payload={"state": "closed"})
    try:
        return _pull(data)
    except (KeyError, TypeError, ValueError):
        raise GitHubFailed("unknown_outcome") from None
