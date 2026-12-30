import json
import time

import httpx
import pytest

from aegisflow.delivery.github_api import GitHubClient, GitHubFailed
from aegisflow.delivery.transport import Remote


def test_request_stops_before_network_when_fence_is_lost():
    calls = []
    client = GitHubClient.from_token(
        "test-token",
        client=httpx.Client(
            transport=httpx.MockTransport(
                lambda request: calls.append(request) or httpx.Response(200, json={})
            )
        ),
    )
    client.before_request = lambda: False
    with pytest.raises(GitHubFailed, match="cancelled"):
        client._request("GET", "https://api.github.com/user")
    assert calls == []


def test_redirect_is_not_followed(tmp_path):
    seen = []

    def handler(request):
        seen.append(request.url.host)
        return httpx.Response(302, headers={"Location": "https://other.invalid/"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    token = tmp_path / "token"
    token.write_text("gh" + "s_" + "a" * 30)
    with pytest.raises(GitHubFailed):
        GitHubClient(token, client=client).repository(Remote(owner="owner", name="repo"))
    assert seen == ["api.github.com"]


def test_malformed_pull_fails_closed(tmp_path):
    client = httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"number": "1"}))
    )
    token = tmp_path / "token"
    token.write_text("gh" + "s_" + "a" * 30)
    with pytest.raises(GitHubFailed) as error:
        GitHubClient(token, client=client).get_pull(Remote(owner="owner", name="repo"), 1)
    assert error.value.code == "unknown_outcome"


def _repo():
    return {
        "id": 42,
        "default_branch": "main",
        "private": True,
        "archived": False,
        "permissions": {"pull": True, "push": True, "admin": False},
        "full_name": "owner/repo",
    }


def _pull(repo_id=42, ref="topic"):
    return {
        "number": 7,
        "html_url": "https://github.com/owner/repo/pull/7",
        "state": "open",
        "merged": False,
        "draft": True,
        "title": "example",
        "head": {"sha": "a" * 40, "ref": ref, "repo": {"id": repo_id}},
        "base": {"sha": "b" * 40, "ref": "main"},
    }


def _client(tmp_path, handler):
    token = tmp_path / "token"
    token.write_text("gh" + "s_" + "a" * 30)
    return GitHubClient(token, client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_success_methods_and_payload(tmp_path):
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.path.endswith("/repo"):
            return httpx.Response(200, json=_repo())
        if request.method == "POST":
            assert json.loads(request.content) == {
                "title": "title",
                "body": "body",
                "head": "topic",
                "base": "main",
                "draft": True,
            }
            return httpx.Response(201, json=_pull())
        if request.url.path.endswith("/pulls"):
            assert request.url.params["state"] == "all"
            assert request.url.params["head"] == "owner:topic"
            return httpx.Response(200, json=[_pull(), _pull(99), _pull(ref="other")])
        return httpx.Response(200, json=_pull())

    client = _client(tmp_path, handler)
    remote = Remote(owner="owner", name="repo")
    repo = client.repository(remote)
    assert (
        repo.id,
        repo.default_branch,
        repo.private,
        repo.archived,
        repo.can_read,
        repo.can_push,
        repo.can_open_pr,
    ) == (42, "main", True, False, True, True, True)
    assert tuple(p.number for p in client.find_pulls(remote, "topic")) == (7,)
    assert client.create_draft(remote, title="title", body="body", head="topic", base="main").number == 7
    assert client.get_pull(remote, 7).head_repo_id == 42
    assert all(
        r.headers["user-agent"] == "aegisflow" and r.headers["x-github-api-version"] == "2022-11-28"
        for r in requests
    )
    assert "gh" + "s_" not in repr(client)


@pytest.mark.parametrize(
    "status,headers,body,code,retry",
    [
        (401, {}, {}, "auth_failed", None),
        (403, {}, {}, "forbidden", None),
        (403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "123"}, {}, "rate_limited", 0),
        (403, {"x-ratelimit-remaining": "9", "x-ratelimit-reset": "123"}, {}, "forbidden", None),
        (429, {"Retry-After": "17"}, {}, "rate_limited", 17),
        (404, {}, {}, "not_found", None),
        (422, {}, {"message": "A pull request already exists"}, "already_exists", None),
        (422, {}, {"message": "bad"}, "invalid", None),
        (500, {}, {}, "unknown_outcome", None),
    ],
)
def test_error_mapping(tmp_path, status, headers, body, code, retry):
    client = _client(tmp_path, lambda request: httpx.Response(status, headers=headers, json=body))
    with pytest.raises(GitHubFailed) as error:
        client.repository(Remote(owner="owner", name="repo"))
    assert (error.value.code, error.value.retry_after) == (code, retry)
    assert "pull request" not in str(error.value)


def test_reset_time_becomes_seconds_to_wait(tmp_path):
    headers = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(time.time()) + 100)}
    client = _client(tmp_path, lambda _: httpx.Response(403, headers=headers, json={}))
    with pytest.raises(GitHubFailed) as error:
        client.get_pull(Remote(owner="owner", name="repo"), 7)
    assert error.value.retry_after is not None and 95 <= error.value.retry_after <= 100


@pytest.mark.parametrize("pages", [2, 9])
def test_pages_are_counted_not_followed(tmp_path, pages):
    """GitHub trả link dạng /repositories/<id>; máy chủ lạ trong link không bao giờ được gọi."""
    seen = []

    def handler(request):
        if request.url.path.endswith("/repo"):
            return httpx.Response(200, json=_repo())
        assert (request.url.host, request.url.path) == ("api.github.com", "/repos/owner/repo/pulls")
        page = int(request.url.params["page"])
        seen.append(page)
        gone = _pull()
        gone["head"]["repo"] = None
        items = [_pull()] if page == pages else [gone] * 100
        return httpx.Response(200, json=items, headers={"Link": '<https://other.invalid/x>; rel="next"'})

    client = _client(tmp_path, handler)
    if pages == 2:
        assert [pull.number for pull in client.find_pulls(Remote(owner="owner", name="repo"), "topic")] == [7]
        assert seen == [1, 2]
        return
    with pytest.raises(GitHubFailed, match="unknown_outcome"):
        client.find_pulls(Remote(owner="owner", name="repo"), "topic")
    assert seen == [1, 2, 3, 4, 5]


@pytest.mark.parametrize(
    "url", ["javascript:alert(1)", "https://github.com.evil.example/a", "http://github.com/a"]
)
def test_pull_link_must_be_on_github(tmp_path, url):
    client = _client(tmp_path, lambda _: httpx.Response(200, json=_pull() | {"html_url": url}))
    with pytest.raises(GitHubFailed, match="unknown_outcome"):
        client.get_pull(Remote(owner="owner", name="repo"), 7)


@pytest.mark.parametrize("value", ["7", True])
def test_wrong_number_types(tmp_path, value):
    data = _pull()
    data["number"] = value
    with pytest.raises(GitHubFailed) as error:
        _client(tmp_path, lambda request: httpx.Response(200, json=data)).get_pull(
            Remote(owner="owner", name="repo"), 7
        )
    assert error.value.code == "unknown_outcome"


def test_over_cap_and_network_failure(tmp_path):
    client = _client(tmp_path, lambda request: httpx.Response(200, content=b"x" * (2 * 1024 * 1024 + 1)))
    with pytest.raises(GitHubFailed, match="unknown_outcome"):
        client.create_draft(Remote(owner="owner", name="repo"), title="t", body="b", head="h", base="b")

    def fail(request):
        raise httpx.ReadError("sensitive content", request=request)

    with pytest.raises(GitHubFailed, match="unknown_outcome") as error:
        _client(tmp_path, fail).get_pull(Remote(owner="owner", name="repo"), 7)
    assert "sensitive" not in str(error.value)


def test_archived_repository_takes_no_pull(tmp_path):
    client = _client(tmp_path, lambda _: httpx.Response(200, json=_repo() | {"archived": True}))
    assert client.repository(Remote(owner="owner", name="repo")).can_open_pr is False


def test_default_client_ignores_proxy_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    client = GitHubClient(tmp_path / "token")
    assert client.client.trust_env is False
    client.client.close()


def test_malformed_post_is_unknown(tmp_path):
    client = _client(tmp_path, lambda request: httpx.Response(201, json={"number": "7"}))
    with pytest.raises(GitHubFailed, match="unknown_outcome"):
        client.create_draft(Remote(owner="owner", name="repo"), title="t", body="b", head="h", base="b")


def test_update_pull_sends_title_and_body(tmp_path):
    def handler(request):
        assert request.method == "PATCH"
        assert request.url.path == "/repos/owner/repo/pulls/7"
        assert json.loads(request.content) == {"title": "new title", "body": "new body"}
        return httpx.Response(200, json=_pull())

    client = _client(tmp_path, handler)
    assert (
        client.update_pull(Remote(owner="owner", name="repo"), 7, title="new title", body="new body").number
        == 7
    )
