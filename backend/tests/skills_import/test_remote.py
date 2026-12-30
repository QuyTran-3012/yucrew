import asyncio
import json

import httpx
import pytest

from aegisflow.skills_import.links import ImportFailure, parse_link
from aegisflow.skills_import.remote import Remote


def run(coroutine):
    return asyncio.run(coroutine)


def test_resolve_commit_before_fetch_and_no_credentials(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid")
    monkeypatch.setenv("GITHUB_TOKEN", "test-value")
    requests = []
    commit = "a" * 40

    def handler(request):
        requests.append(request)
        assert "authorization" not in request.headers and "cookie" not in request.headers
        if request.url.path == "/repos/team/repo":
            return httpx.Response(200, json={"default_branch": "main"})
        if request.url.path.endswith("/commits/main"):
            return httpx.Response(200, text=commit)
        assert str(request.url) == f"https://codeload.github.com/team/repo/tar.gz/{commit}"
        return httpx.Response(200, content=b"archive")

    async def scenario():
        async with Remote(transport=httpx.MockTransport(handler)) as remote:
            result = await remote.fetch(parse_link("https://github.com/team/repo"))
            assert result.commit == commit and result.archive == b"archive"

    run(scenario())
    assert len(requests) == 3


@pytest.mark.parametrize(
    "status,headers,code",
    [
        (404, {}, "not_found"),
        (403, {"x-ratelimit-remaining": "0"}, "rate_limited"),
        (429, {}, "rate_limited"),
        (500, {}, "network_error"),
    ],
)
def test_status_codes(status, headers, code):
    async def scenario():
        async with Remote(
            transport=httpx.MockTransport(lambda _: httpx.Response(status, headers=headers))
        ) as remote:
            with pytest.raises(ImportFailure, match=code):
                await remote.json("https://api.github.com/repos/team/repo")

    run(scenario())


@pytest.mark.parametrize("from_link,code", [(True, "private_repository"), (False, "not_found")])
def test_private_and_unknown_are_indistinguishable(from_link, code):
    async def scenario():
        async with Remote(transport=httpx.MockTransport(lambda _: httpx.Response(404))) as remote:
            with pytest.raises(ImportFailure, match=code):
                await remote.fetch(parse_link("https://github.com/team/repo"), from_link=from_link)

    run(scenario())


@pytest.mark.parametrize(
    "target",
    [
        "https://evil.test/file",
        "http://api.github.com/file",
        "https://user@api.github.com/file",
        "https://api.github.com:444/file",
    ],
)
def test_redirect_to_disallowed_host_or_scheme(target):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(302, headers={"location": target})

    async def scenario():
        async with Remote(transport=httpx.MockTransport(handler)) as remote:
            with pytest.raises(ImportFailure, match="network_error"):
                await remote.json("https://api.github.com/start")

    run(scenario())
    assert len(calls) == 1


@pytest.mark.parametrize("redirects", [2, 3])
def test_allowed_redirects_are_bounded(redirects):
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) <= redirects:
            return httpx.Response(302, headers={"location": "https://skills.sh/next"})
        return httpx.Response(200, json={"ok": True})

    async def scenario():
        async with Remote(transport=httpx.MockTransport(handler)) as remote:
            if redirects == 3:
                with pytest.raises(ImportFailure, match="network_error"):
                    await remote.json("https://api.github.com/start")
            else:
                assert await remote.json("https://api.github.com/start") == {"ok": True}

    run(scenario())
    assert len(calls) == 3


class Chunks(httpx.AsyncByteStream):
    def __init__(self, size=0, slow=False):
        self.size = size
        self.slow = slow
        self.closed = False
        self.reads = 0

    async def __aiter__(self):
        for _ in range(self.size // 65536 + 1):
            self.reads += 1
            if self.slow:
                await asyncio.sleep(1)
            yield b"x" * 65536

    async def aclose(self):
        self.closed = True


@pytest.mark.parametrize("kind,limit", [("json", 2 * 1024 * 1024), ("archive", 30 * 1024 * 1024)])
def test_stream_limits_and_closing(kind, limit):
    stream = Chunks(limit + 65536)

    async def scenario():
        async with Remote(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=stream))
        ) as remote:
            with pytest.raises(ImportFailure, match="too_large"):
                if kind == "json":
                    await remote.json("https://api.github.com/data")
                else:
                    await remote.archive("https://codeload.github.com/data")

    run(scenario())
    assert stream.closed and stream.reads == limit // 65536 + 1


@pytest.mark.parametrize("budget", ["call", "search"])
def test_slow_stream_deadlines(budget):
    stream = Chunks(slow=True)

    async def scenario():
        async with Remote(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=stream))
        ) as remote:
            if budget == "call":
                remote.call_seconds = 0.01
            else:
                remote.deadline = asyncio.get_running_loop().time() + 0.01
            with pytest.raises(ImportFailure, match="network_error"):
                await remote.json("https://api.github.com/data")

    run(scenario())
    assert stream.closed


@pytest.mark.parametrize("data", [b"not json", b"[]", json.dumps({"sha": "short"}).encode()])
def test_malformed_metadata(data):
    async def scenario():
        async with Remote(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, content=data))
        ) as remote:
            with pytest.raises(ImportFailure, match="network_error"):
                await remote.fetch(parse_link("https://github.com/team/repo/tree/main"))

    run(scenario())


def test_transport_failure_is_sanitized():
    def handler(request):
        raise httpx.ConnectError("untrusted response", request=request)

    async def scenario():
        async with Remote(transport=httpx.MockTransport(handler)) as remote:
            with pytest.raises(ImportFailure) as caught:
                await remote.json("https://api.github.com/data")
            assert str(caught.value) == "network_error"

    run(scenario())


def test_invalid_redirect_url_is_sanitized():
    async def scenario():
        transport = httpx.MockTransport(
            lambda _: httpx.Response(302, headers={"location": "https://api.github.com:invalid/data"})
        )
        async with Remote(transport=transport) as remote:
            with pytest.raises(ImportFailure, match="network_error"):
                await remote.json("https://api.github.com/data")

    run(scenario())


def test_expired_search_makes_no_call():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"ok": True})

    async def scenario():
        async with Remote(transport=httpx.MockTransport(handler)) as remote:
            remote.deadline = asyncio.get_running_loop().time() - 1
            with pytest.raises(ImportFailure, match="network_error"):
                await remote.json("https://api.github.com/data")

    run(scenario())
    assert calls == []


def test_unrequested_http_compression_is_rejected_before_decoding():
    import gzip

    async def scenario():
        response = httpx.Response(
            200, headers={"content-encoding": "gzip"}, content=gzip.compress(b'{"ok":true}')
        )
        async with Remote(transport=httpx.MockTransport(lambda _: response)) as remote:
            with pytest.raises(ImportFailure, match="network_error"):
                await remote.json("https://api.github.com/data")

    run(scenario())


def test_commit_uses_sha_media_type():
    commit = "a" * 40

    def handler(request):
        if "/commits/" in request.url.path:
            assert request.headers.get("accept") == "application/vnd.github.sha"
            return httpx.Response(200, text=commit)
        return httpx.Response(200, content=b"archive")

    async def scenario():
        async with Remote(transport=httpx.MockTransport(handler)) as remote:
            result = await remote.fetch(parse_link("https://github.com/team/repo/tree/main"))
            assert result.commit == commit

    run(scenario())


def test_slash_branch_resolves_and_returns_remaining_path():
    calls = []
    commit = "a" * 40

    def handler(request):
        calls.append(request.url.raw_path.decode())
        if "/commits/" in request.url.path:
            return httpx.Response(200, text=commit) if "feature%2Ftopic" in calls[-1] else httpx.Response(404)
        return httpx.Response(200, content=b"archive")

    async def scenario():
        async with Remote(transport=httpx.MockTransport(handler)) as remote:
            result = await remote.fetch(
                parse_link("https://github.com/team/repo/tree/feature/topic/skills/demo")
            )
            assert result.path == "skills/demo"

    run(scenario())
    assert len(calls) == 3


def test_default_branch_missing_does_not_consume_skill_name():
    calls = []

    def handler(request):
        calls.append(str(request.url))
        if request.url.path == "/repos/team/repo":
            return httpx.Response(200, json={"default_branch": "main"})
        return httpx.Response(404)

    async def scenario():
        async with Remote(transport=httpx.MockTransport(handler)) as remote:
            with pytest.raises(ImportFailure, match="private_repository"):
                await remote.fetch(parse_link("https://skills.sh/team/repo/demo"))

    run(scenario())
    assert len(calls) == 2
