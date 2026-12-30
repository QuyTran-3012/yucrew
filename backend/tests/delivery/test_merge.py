from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest

from aegisflow.delivery.git import commit_tree, run_git
from aegisflow.delivery.merge import perform_merge, tree_matches
from aegisflow.delivery.transport import Remote, Transport, TransportFailed
from tests.delivery.test_github_merge import SHA, client

REMOTE = Remote(owner="owner", name="repo")


@pytest.fixture
def trees(tmp_path):
    remote, clone = tmp_path / "remote.git", tmp_path / "clone.git"
    remote.mkdir()
    run_git(remote, "init", "--bare", "-q")
    tree = run_git(remote, "mktree", input=b"").decode().strip()
    # Commit gốc không có parent.
    from aegisflow.delivery.git import _run

    env = {
        f"GIT_{who}_{key}": value
        for who in ("AUTHOR", "COMMITTER")
        for key, value in (("NAME", "Test"), ("EMAIL", "test@localhost"))
    }
    base = _run(remote, ("commit-tree", tree), b"base", None, 60, 1024, env).decode().strip()
    at = datetime(2026, 1, 1, tzinfo=UTC)
    head = commit_tree(remote, tree, base, message="head", at=at)
    squash = commit_tree(remote, tree, base, message="squash", at=at)
    run_git(remote, "update-ref", "refs/heads/main", squash)
    run_git(remote, "update-ref", "refs/heads/topic", head)
    run_git(tmp_path, "clone", "--bare", str(remote), str(clone))
    transport = Transport(None, allow_file=True, url_for=lambda _: str(remote))
    return SimpleNamespace(
        remote=remote, clone=clone, base=base, head=head, sha=squash, tree=tree, transport=transport, at=at
    )


def test_tree_requires_reachability_and_matching_tree(trees):
    t = trees
    assert t.sha != t.head
    assert tree_matches(t.clone, t.transport, REMOTE, base_branch="main", merge_sha=t.sha, head_sha=t.head)
    assert not tree_matches(
        t.clone, t.transport, REMOTE, base_branch="main", merge_sha=t.head, head_sha=t.head
    )
    blob = run_git(t.remote, "hash-object", "-w", "--stdin", input=b"different").decode().strip()
    tree = run_git(t.remote, "mktree", input=f"100644 blob {blob}\tfile\n".encode()).decode().strip()
    changed = commit_tree(t.remote, tree, t.sha, message="changed", at=t.at)
    run_git(t.remote, "update-ref", "refs/heads/main", changed)
    assert not tree_matches(
        t.clone, t.transport, REMOTE, base_branch="main", merge_sha=changed, head_sha=t.head
    )


def test_tree_fetch_failure_is_not_mismatch(trees):
    t = trees
    transport = Transport(None, allow_file=True, url_for=lambda _: str(t.remote / "missing"))
    with pytest.raises(TransportFailed):
        tree_matches(t.clone, transport, REMOTE, base_branch="main", merge_sha=t.sha, head_sha=t.head)


def pull_json(**changes):
    return (
        dict(
            number=1,
            html_url="https://github.com/owner/repo/pull/1",
            state="open",
            merged=False,
            draft=False,
            node_id="node",
            head=dict(sha=SHA, ref="topic", repo=dict(id=1)),
            base=dict(sha="b" * 40, ref="main"),
            merge_commit_sha=None,
        )
        | changes
    )


@pytest.mark.parametrize(
    "mode,expected,calls",
    [
        ("normal", "merged", 1),
        ("draft", "merged", 1),
        ("already", "merged", 0),
        ("changed", "refused", 0),
        ("changed_ready", "refused", 0),
        ("closed", "refused", 0),
        ("lost_merged", "merged", 1),
        ("lost_open", "unknown", 1),
        ("lost_unreadable", "unknown", 1),
        ("405", "refused", 1),
        ("409", "refused", 1),
        ("422", "refused", 1),
    ],
)
def test_perform_once(tmp_path, mode, expected, calls):
    seen, reads = [], []
    merged, ready = [mode == "already"], [False]
    squash_sha = "c" * 40

    def handler(request):
        if request.method == "PUT":
            seen.append(request)
            if mode.isdecimal():
                return httpx.Response(int(mode), json={})
            merged[0] = mode != "lost_open"
            if mode.startswith("lost"):
                raise httpx.ReadTimeout("private", request=request)
            return httpx.Response(200, json=dict(merged=True, sha=squash_sha))
        if request.method == "POST":
            ready[0] = True
            return httpx.Response(
                200, json={"data": {"markPullRequestReadyForReview": {"pullRequest": {"id": "node"}}}}
            )
        reads.append(1)
        if mode == "lost_unreadable" and len(reads) > 1:
            return httpx.Response(503, json={})
        data = pull_json(draft=mode in ("draft", "changed_ready") and not ready[0])
        if mode == "changed" or mode == "changed_ready" and ready[0]:
            data["head"] = dict(sha="d" * 40, ref="topic", repo=dict(id=1))
        if mode == "closed":
            data["state"] = "closed"
        if merged[0]:
            data.update(merged=True, state="closed", merge_commit_sha=squash_sha)
        return httpx.Response(200, json=data)

    result = perform_merge(
        client(tmp_path, handler), REMOTE, number=1, head_sha=SHA, title="REQ: title", body="metadata"
    )
    assert result.state == expected
    assert len(seen) == calls
    if expected == "merged":
        assert result.sha == squash_sha and result.sha != SHA
    if mode.startswith("lost"):
        assert len(reads) == 2
    if mode.isdecimal():
        assert result.code == {"405": "not_mergeable", "409": "head_changed", "422": "invalid"}[mode]


def test_merge_commit_absent_from_fetched_history_is_not_verified(trees):
    t = trees
    orphan = commit_tree(t.remote, t.tree, t.base, message="not reachable", at=t.at)
    assert not tree_matches(
        t.clone, t.transport, REMOTE, base_branch="main", merge_sha=orphan, head_sha=t.head
    )
