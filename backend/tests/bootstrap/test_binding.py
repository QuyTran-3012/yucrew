import hashlib
import os
import subprocess

import pytest
from pydantic import ValidationError

from aegisflow.bootstrap.binding import Target, consent_digest, seed


@pytest.mark.parametrize("field", ["owner", "name"])
@pytest.mark.parametrize(
    "value", ["../bad", "bad\x01", 'bad"name', "repo.git", "a" * 101, ".repo", "-repo", "a..b"]
)
def test_target_rejects_unsafe_names(field, value):
    with pytest.raises(ValidationError):
        Target.model_validate(
            {"owner": "Example", "name": "demo", "visibility": "private", "branch": "main"} | {field: value}
        )


@pytest.mark.parametrize(
    "branch",
    [
        "HEAD",
        "../bad",
        "a..b",
        "a b",
        "a.lock",
        "a/@{b",
        "-main",
        "a//b",
        "a.",
        "a\\b",
        "@",
        "a/.hidden",
        "a\x7f",
    ],
)
def test_target_rejects_invalid_branches(branch):
    with pytest.raises(ValidationError):
        Target(owner="Example", name="demo", visibility="private", branch=branch)


def test_seed_and_digest_bind_every_choice():
    target = Target(owner="Example", name="demo", visibility="private", branch="feature/start")
    result = subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "check-ref-format", "--branch", target.branch],
        env=os.environ | {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"},
        timeout=5,
        capture_output=True,
    )
    assert result.returncode == 0
    path, text = seed(target, None)
    assert path == "README.md"
    assert text == "# demo\n"
    digest = hashlib.sha256(text.encode()).hexdigest()
    operations = ("create_repository", "create_seed")
    original = consent_digest("a" * 64, target, digest, operations)
    assert original == consent_digest("a" * 64, target, digest, operations[::-1])
    for field, value in [
        ("owner", "Another"),
        ("name", "other"),
        ("visibility", "public"),
        ("branch", "next"),
    ]:
        assert original != consent_digest(
            "a" * 64, target.model_copy(update={field: value}), digest, operations
        )
    assert original != consent_digest("b" * 64, target, digest, operations)
    assert original != consent_digest("a" * 64, target, "b" * 64, operations)
    assert original != consent_digest("a" * 64, target, digest, operations[:1])
