import json

import httpx
import pytest

from aegisflow.delivery.github_api import GitHubClient, GitHubFailed, PullInfo
from aegisflow.delivery.protection import Protection, merge_blockers
from aegisflow.delivery.transport import Remote

REMOTE = Remote(owner="owner", name="repo")
SHA = "a" * 40


@pytest.mark.parametrize("status", [502, 503, 504, None])
def test_repository_network_errors_are_distinct_from_unknown_outcomes(tmp_path, status):
    def handler(request):
        if status is None:
            raise httpx.ReadTimeout("private", request=request)
        return httpx.Response(status)

    with pytest.raises(GitHubFailed, match="network_failed"):
        client(tmp_path, handler).repository(REMOTE, network_read=True)


@pytest.mark.parametrize("status, code", [(401, "auth_failed"), (404, "not_found"), (500, "unknown_outcome")])
def test_repository_non_network_responses_are_distinct(tmp_path, status, code):
    with pytest.raises(GitHubFailed, match=code):
        client(tmp_path, lambda _: httpx.Response(status)).repository(REMOTE, network_read=True)


def test_create_pull_is_never_retried_after_network_failure(tmp_path):
    calls = []

    def handler(request):
        calls.append(request.method)
        raise httpx.ReadTimeout("private", request=request)

    with pytest.raises(GitHubFailed, match="unknown_outcome"):
        client(tmp_path, handler).create_draft(REMOTE, title="title", body="body", head="branch", base="main")
    assert calls == ["POST"]


def client(tmp_path, handler):
    token = tmp_path / "token"
    token.write_text("gh" + "s_" + "x" * 30)
    return GitHubClient(token, client=httpx.Client(transport=httpx.MockTransport(handler)))


def pull(**changes):
    return PullInfo(
        number=1,
        url="https://github.com/owner/repo/pull/1",
        state="open",
        merged=False,
        draft=True,
        head_sha=SHA,
        head_ref="topic",
        head_repo_id=1,
        base_ref="main",
        base_sha="b" * 40,
        **changes,
    )


def rule(context, ruleset=1):
    return {
        "type": "required_status_checks",
        "ruleset_id": ruleset,
        "parameters": {
            "strict_required_status_checks_policy": True,
            "required_status_checks": [{"context": context}],
        },
    }


def test_protection_union_and_escaped_branch(tmp_path):
    def handler(request):
        if "/rules/branches/" in str(request.url):
            assert b"feature%2Fone" in request.url.raw_path
            return httpx.Response(200, json=[rule("rule")])
        if "/rulesets/" in request.url.path:
            assert request.url.params["includes_parents"] == "true"
            return httpx.Response(200, json={"current_user_can_bypass": "never"})
        return httpx.Response(
            200,
            json={
                "required_status_checks": {
                    "strict": True,
                    "contexts": ["classic"],
                    "checks": [{"context": "rule"}],
                },
                "enforce_admins": {"enabled": True},
            },
        )

    result = client(tmp_path, handler).protection(REMOTE, "feature/one")
    assert result == Protection(
        required=("classic", "rule"), strict=True, bypassable=False, merge_queue=False, readable=True
    )


@pytest.mark.parametrize(
    "classic, bypass, readable, expected",
    [
        (404, "always", True, True),
        (403, "never", True, False),
        (403, "always", False, True),
        (404, None, True, True),
    ],
)
def test_protection_permissions(tmp_path, classic, bypass, readable, expected):
    def handler(request):
        if "/rules/branches/" in request.url.path:
            return httpx.Response(200, json=[rule("ci")])
        if "/rulesets/" in request.url.path:
            return httpx.Response(200, json={} if bypass is None else {"current_user_can_bypass": bypass})
        return httpx.Response(classic, json={})

    p = client(tmp_path, handler).protection(REMOTE, "main")
    assert (p.readable, p.bypassable) == (readable, expected)
    if expected:
        assert "protection_bypassable" in merge_blockers(
            p, {"ci": "success"}, pull(), head_sha=SHA, base_branch="main"
        )


def test_checks_latest_and_worst(tmp_path):
    def handler(request):
        if request.url.path.endswith("check-runs"):
            return httpx.Response(
                200,
                json={
                    "total_count": 3,
                    "check_runs": [
                        {
                            "name": "ci",
                            "status": "completed",
                            "conclusion": "failure",
                            "started_at": "2026-01-01T00:00:00Z",
                            "id": 1,
                        },
                        {
                            "name": "ci",
                            "status": "completed",
                            "conclusion": "neutral",
                            "started_at": "2026-01-02T00:00:00Z",
                            "id": 2,
                        },
                        {
                            "name": "other",
                            "status": "queued",
                            "conclusion": None,
                            "started_at": None,
                            "id": 3,
                        },
                    ],
                },
            )
        return httpx.Response(200, json={"statuses": [{"context": "ci", "state": "failure"}]})

    assert client(tmp_path, handler).check_states(REMOTE, SHA) == {"ci": "failure", "other": "pending"}


@pytest.mark.parametrize(
    "status,code",
    [
        (405, "not_mergeable"),
        (409, "head_changed"),
        (422, "invalid"),
        (500, "unknown_outcome"),
        (None, "unknown_outcome"),
    ],
)
def test_squash_single_attempt(tmp_path, status, code):
    seen = []

    def handler(request):
        seen.append(request)
        if status is None:
            raise httpx.ReadTimeout("private", request=request)
        return httpx.Response(status, json={"message": "private"})

    with pytest.raises(GitHubFailed) as error:
        client(tmp_path, handler).squash(REMOTE, 1, head_sha=SHA, title="title", body="body")
    assert str(error.value) == code
    assert len(seen) == 1 and seen[0].method == "PUT"
    assert json.loads(seen[0].content) == {
        "sha": SHA,
        "merge_method": "squash",
        "commit_title": "title",
        "commit_message": "body",
    }


def test_squash_and_graphql(tmp_path):
    def handler(request):
        if request.method == "PUT":
            return httpx.Response(200, json={"merged": True, "sha": SHA})
        return httpx.Response(200, json={"errors": [{"message": "private"}]})

    c = client(tmp_path, handler)
    assert c.squash(REMOTE, 1, head_sha=SHA, title="t", body="b") == SHA
    with pytest.raises(GitHubFailed, match="unknown_outcome"):
        c.mark_ready(REMOTE, pull(node_id="node"))


def test_blockers_all_and_safe_names():
    p = Protection(
        required=("bad\nname", "ci", "missing"),
        strict=False,
        bypassable=True,
        merge_queue=True,
        readable=False,
    )
    result = merge_blockers(
        p,
        {"bad\nname": "failure", "ci": "pending"},
        pull().model_copy(update={"state": "closed", "merged": True}),
        head_sha="b" * 40,
        base_branch="other",
    )
    assert result == (
        "protection_unreadable",
        "protection_bypassable",
        "merge_queue_unsupported",
        "branch_not_strict",
        "check_failed:invalid_name",
        "check_pending:ci",
        "check_missing:missing",
        "pull_closed",
        "pull_merged",
        "head_changed",
        "base_branch_changed",
    )


def test_pagination_and_limit(tmp_path):
    seen = []

    def handler(request):
        page = int(request.url.params["page"])
        seen.append(page)
        if request.url.path.endswith("check-runs"):
            runs = (
                [
                    {
                        "name": f"ci{i}",
                        "id": i,
                        "started_at": None,
                        "status": "completed",
                        "conclusion": "skipped",
                    }
                    for i in range(100)
                ]
                if page == 1
                else []
            )
            return httpx.Response(200, json={"check_runs": runs, "total_count": 100})
        return httpx.Response(200, json={"statuses": []})

    assert len(client(tmp_path, handler).check_states(REMOTE, SHA)) == 100
    assert seen == [1, 2, 1]

    def endless(request):
        return httpx.Response(200, json={"check_runs": [{}] * 100})

    with pytest.raises(GitHubFailed, match="unknown_outcome"):
        client(tmp_path, endless).check_states(REMOTE, SHA)


@pytest.mark.parametrize("response", [{"merged": False, "sha": SHA}, {"merged": True, "sha": "bad"}, {}])
def test_invalid_merge_receipt(tmp_path, response):
    with pytest.raises(GitHubFailed, match="unknown_outcome"):
        client(tmp_path, lambda _: httpx.Response(200, json=response)).squash(
            REMOTE, 1, head_sha=SHA, title="t", body="b"
        )


def test_close_and_pull_optional_fields(tmp_path):
    def handler(request):
        assert request.method == "PATCH" and json.loads(request.content) == {"state": "closed"}
        return httpx.Response(
            200,
            json={
                "number": 1,
                "html_url": "https://github.com/owner/repo/pull/1",
                "state": "closed",
                "merged": True,
                "draft": False,
                "node_id": "node",
                "merged_at": "date",
                "merge_commit_sha": SHA,
                "head": {"sha": SHA, "ref": "topic", "repo": {"id": 1}},
                "base": {"sha": SHA, "ref": "main"},
            },
        )

    result = client(tmp_path, handler).close_pull(REMOTE, 1)
    assert (result.state, result.node_id, result.merged_at, result.merge_commit_sha) == (
        "closed",
        "node",
        "date",
        SHA,
    )


def test_blockers_pass_and_missing():
    p = Protection(required=("ci",), strict=True, bypassable=False, merge_queue=False, readable=True)
    assert merge_blockers(p, {"ci": "success"}, pull(), head_sha=SHA, base_branch="main") == ()
    p = p.model_copy(update={"required": (), "strict": False})
    assert merge_blockers(p, {}, pull(), head_sha=SHA, base_branch="main") == (
        "protection_missing",
        "branch_not_strict",
    )


def test_classic_bypass_and_queue(tmp_path):
    def handler(request):
        if "/rules/branches/" in request.url.path:
            return httpx.Response(200, json=[{"type": "merge_queue"}])
        return httpx.Response(
            200,
            json={
                "required_status_checks": {"strict": True, "contexts": ["ci"], "checks": []},
                "enforce_admins": {"enabled": False},
            },
        )

    p = client(tmp_path, handler).protection(REMOTE, "main")
    assert p.required == () and p.bypassable and p.merge_queue and not p.strict


def test_ready_success(tmp_path):
    def handler(request):
        assert request.url.path == "/graphql"
        assert json.loads(request.content)["variables"] == {"id": "node"}
        return httpx.Response(
            200, json={"data": {"markPullRequestReadyForReview": {"pullRequest": {"id": "node"}}}}
        )

    client(tmp_path, handler).mark_ready(REMOTE, pull(node_id="node"))


def test_merge_422_is_invalid_even_with_duplicate_message(tmp_path):
    c = client(tmp_path, lambda _: httpx.Response(422, json={"message": "A pull request already exists"}))
    with pytest.raises(GitHubFailed, match="^invalid$"):
        c.squash(REMOTE, 1, head_sha=SHA, title="t", body="b")


def test_queued_rerun_replaces_an_older_success(tmp_path):
    old = {"name": "ci", "id": 1, "started_at": "2026-01-01T00:00:00Z", "status": "completed"}
    runs = [old | {"conclusion": "success"}, {"name": "ci", "id": 2, "started_at": None, "status": "queued"}]

    def handler(request):
        if request.url.path.endswith("check-runs"):
            return httpx.Response(200, json={"check_runs": runs})
        return httpx.Response(200, json={"statuses": []})

    assert client(tmp_path, handler).check_states(REMOTE, SHA) == {"ci": "pending"}


@pytest.mark.parametrize("enforced", [True, False])
def test_hidden_rules_need_enforced_classic_protection(tmp_path, enforced):
    def handler(request):
        if "/rules/branches/" in request.url.path:
            return httpx.Response(403, json={"message": "Upgrade"})
        if not enforced:
            return httpx.Response(404, json={})
        checks = {"strict": True, "contexts": ["ci"], "checks": []}
        return httpx.Response(
            200, json={"required_status_checks": checks, "enforce_admins": {"enabled": True}}
        )

    assert client(tmp_path, handler).protection(REMOTE, "main").readable is enforced
