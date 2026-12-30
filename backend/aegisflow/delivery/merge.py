"""Merge một lần; nhận lại kết quả khi phản hồi bị mất."""

import re
from pathlib import Path
from typing import Literal
from uuid import uuid4

from aegisflow.contracts.base import Contract
from aegisflow.delivery.git import run_git
from aegisflow.delivery.github_api import GitHubClient, GitHubFailed, PullInfo
from aegisflow.delivery.transport import Remote, Transport


class Outcome(Contract):
    state: Literal["merged", "refused", "unknown"]
    sha: str | None = None
    code: str | None = None
    retry_after: int | None = None


def tree_matches(
    clone: Path, transport: Transport, remote: Remote, *, base_branch: str, merge_sha: str, head_sha: str
) -> bool:
    if any(re.fullmatch(r"[0-9a-f]{40}", sha) is None for sha in (merge_sha, head_sha)):
        raise ValueError("sha_invalid")
    ref = f"refs/aegisflow/remote/merge-{uuid4().hex}"
    transport.fetch(clone, remote, base_branch, ref)
    try:
        kind = run_git(clone, "cat-file", "--batch-check=%(objecttype)", input=f"{merge_sha}\n".encode())
        if kind.strip() != b"commit":
            return False
        reachable = not run_git(clone, "rev-list", "--max-count=1", merge_sha, "--not", ref).strip()
        return reachable and run_git(clone, "rev-parse", f"{merge_sha}^{{tree}}") == run_git(
            clone, "rev-parse", f"{head_sha}^{{tree}}"
        )
    finally:
        run_git(clone, "update-ref", "-d", ref)


def _adopt(pull: PullInfo, head_sha: str) -> Outcome:
    if pull.head_sha == head_sha and pull.merge_commit_sha:
        return Outcome(state="merged", sha=pull.merge_commit_sha)
    return Outcome(state="unknown", code="head_changed" if pull.head_sha != head_sha else "unknown_outcome")


def perform_merge(
    github: GitHubClient, remote: Remote, *, number: int, head_sha: str, title: str, body: str
) -> Outcome:
    try:
        pull = github.get_pull(remote, number)
        if pull.merged:
            return _adopt(pull, head_sha)
        if pull.head_sha != head_sha or pull.state != "open":
            return Outcome(
                state="refused", code="head_changed" if pull.head_sha != head_sha else "pull_closed"
            )
        if pull.draft:
            github.mark_ready(remote, pull)
            pull = github.get_pull(remote, number)
            if pull.merged:
                return _adopt(pull, head_sha)
            if pull.head_sha != head_sha or pull.state != "open" or pull.draft:
                return Outcome(
                    state="refused", code="head_changed" if pull.head_sha != head_sha else "pull_changed"
                )
        sha = github.squash(remote, number, head_sha=head_sha, title=title, body=body)
        return Outcome(state="merged", sha=sha)
    except GitHubFailed as exc:
        if exc.code != "unknown_outcome":
            return Outcome(state="refused", code=exc.code, retry_after=exc.retry_after)
        try:
            pull = github.get_pull(remote, number)
        except GitHubFailed:
            return Outcome(state="unknown", code=exc.code)
        return _adopt(pull, head_sha) if pull.merged else Outcome(state="unknown", code=exc.code)
