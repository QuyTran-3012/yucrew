import pytest
from pydantic import ValidationError

from aegisflow.contracts.repositories import RepositoryBinding, RepositoryPermissions


def make_binding(**changes):
    values = dict(
        repository_id="r",
        project_id="p",
        url="https://github.com/o/r",
        default_branch="main",
        profile_ref="p",
        permissions=RepositoryPermissions(can_read=True),
        permission_revision=1,
        epoch=0,
        revision=1,
        status="registered",
        github_repo_id=1,
        remote_sha="a" * 40,
        checked_at="2020-01-01T00:00:00Z",
    )
    values.update(changes)
    return RepositoryBinding.model_validate(values)


@pytest.mark.parametrize(
    "url",
    [
        "https://user:" + "fake" + "-canary@github.com/o/r",
        "https://github.com/o/r?x=1",
        "https://github.com/o/r#x",
        "https://evil.test/o/r",
        "file:///tmp/r",
        "ext::sh -c id",
    ],
)
def test_binding_rejects_unsafe_url(url):
    with pytest.raises(ValidationError) as e:
        make_binding(url=url)
    assert "fake" + "-canary" not in str(e.value)


def test_ready_requires_verified_identity():
    for field in ("github_repo_id", "remote_sha"):
        with pytest.raises(ValidationError):
            make_binding(status="ready", **{field: None})


def test_unchecked_permission_is_none():
    assert make_binding(status="registered").permissions.can_push is None


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com:443/o/r",
        "https://github.com/o/r/x",
        "https://github.com/./r",
        "https://github.com/o/..",
        "https://github.com/o/r%20",
        "https://github.com/o/r\n",
        "https://gіthub.com/o/r",
        "ssh://x@github.com/o/r",
    ],
)
def test_url_redaction(url):
    with pytest.raises(ValidationError) as e:
        make_binding(url=url)
    assert url not in str(e.value)
    assert url not in repr(e.value)
    assert url not in repr(e.value.errors(include_input=False))


def test_normalized_identity():
    bindings = [
        make_binding(url=url)
        for url in (
            "https://github.com/Owner/Repo.git",
            "git@github.com:owner/repo",
            "ssh://git@github.com/OWNER/REPO.git",
        )
    ]
    assert {b.identity for b in bindings} == {"owner/repo"}
    assert all(not b.url.endswith(".git") for b in bindings)


def test_ready_requires_check_and_read():
    for change in (
        {"checked_at": None},
        {"permissions": RepositoryPermissions(can_read=False)},
        {"permissions": RepositoryPermissions()},
    ):
        with pytest.raises(ValidationError):
            make_binding(status="ready", **change)
    with pytest.raises(ValidationError):
        make_binding(checked_at="2020-01-01T00:00:00")


def test_repository_enum_values_and_revisions():
    from aegisflow.contracts.repositories import OperationStatus, RepositoryAction, RepositoryStatus

    assert {item.value for item in RepositoryStatus} == {
        "registered",
        "checking",
        "permission_denied",
        "cloning",
        "clone_failed",
        "ready",
        "syncing",
        "sync_failed",
        "disabled",
        "archived",
    }
    assert {item.value for item in RepositoryAction} == {
        "check-access",
        "clone",
        "sync",
        "disable",
        "enable",
        "archive",
    }
    assert {item.value for item in OperationStatus} == {"running", "succeeded", "failed", "unknown"}
    for change in ({"permission_revision": 0}, {"revision": 0}, {"epoch": -1}):
        with pytest.raises(ValidationError):
            make_binding(**change)


@pytest.mark.parametrize("position", ["userinfo", "query", "fragment"])
def test_url_canary_redacted(position):
    canary = "private" + "-marker-8675309"
    urls = {
        "userinfo": f"https://user:{canary}@github.com/o/r",
        "query": f"https://github.com/o/r?token={canary}",
        "fragment": f"https://github.com/o/r#{canary}",
    }
    with pytest.raises(ValidationError) as e:
        make_binding(url=urls[position])
    assert canary not in str(e.value)
    assert canary not in repr(e.value)
    assert canary not in repr(e.value.errors(include_input=False))
