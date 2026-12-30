import hashlib
import os
import subprocess
from collections.abc import Mapping
from pathlib import Path

import pytest

from aegisflow.contracts.artifacts import Verify, VerifyCommand, VerifySuite
from aegisflow.contracts.entities import Scope
from aegisflow.delivery.candidate import DeliveryRejected
from aegisflow.quality.junit import CaseResult
from aegisflow.quality.repro import (
    ReproVerdict,
    file_digests,
    is_test_path,
    prove_failure,
    repro_patch_problem,
)
from aegisflow.quality.runner import SuiteReceipt


def git(repo: Path, *args: str, data: bytes | None = None) -> str:
    result = subprocess.run(
        ("git", "-c", "core.hooksPath=/dev/null", *args),
        cwd=repo,
        input=data,
        env={
            **os.environ,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_AUTHOR_NAME": "Fixture",
            "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
            "GIT_COMMITTER_NAME": "Fixture",
            "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
        },
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=10,
        check=True,
    )
    return result.stdout.strip().decode()


def commit(repo: Path, files: Mapping[str, bytes | str | None], parent: str | None = None) -> str:
    for path in repo.glob("**/*"):
        if path.name != ".git" and ".git" not in path.parts:
            if path.is_dir() and not path.is_symlink():
                for child in sorted(path.glob("**/*"), reverse=True):
                    if child.is_file() or child.is_symlink():
                        child.unlink()
                path.rmdir()
            elif path.exists() or path.is_symlink():
                path.unlink()
    for name, content in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, str):
            path.symlink_to(content)
        else:
            assert content is not None
            path.write_bytes(content)
    git(repo, "add", "-A")
    env = {
        "GIT_AUTHOR_NAME": "Fixture",
        "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
        "GIT_COMMITTER_NAME": "Fixture",
        "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
    }
    args = ("commit", "-qm", "fixture")
    result = subprocess.run(
        ("git", "-c", "core.hooksPath=/dev/null", *args),
        cwd=repo,
        env={**os.environ, **env, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"},
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=10,
    )
    del result
    return git(repo, "rev-parse", "HEAD")


def receipt(*, cases=(), failures=(), verify=True):
    return SuiteReceipt(
        verify=(
            Verify(
                scope=Scope.REQUEST,
                snapshot_id="snap",
                head_sha="a" * 40,
                commands=(VerifyCommand(cmd="check", exit_code=1, duration_s=1, output_tail=""),),
                suites=(
                    VerifySuite(id="unit", executed=1, passed=0, failed=1, skipped=0, test_ids=("c::bad",)),
                ),
                passed=False,
            )
            if verify
            else None
        ),
        blocked=None,
        cases=cases,
        failures=failures,
    )


@pytest.mark.parametrize(
    ("receipt_value", "suite", "test_id", "reason"),
    [
        (receipt(verify=False), "unit", "c::bad", "environment_missing"),
        (receipt(failures=(("unit", "timeout"),)), "unit", "c::bad", "timeout"),
        (receipt(), "missing", "c::bad", "not_run"),
        (
            receipt(
                cases=(
                    ("unit", (CaseResult(id="c::bad", status="skipped", duration=None, message="skipped"),)),
                )
            ),
            "unit",
            "c::bad",
            "not_run",
        ),
        (
            receipt(
                cases=(("unit", (CaseResult(id="c::bad", status="passed", duration=None, message=None),)),)
            ),
            "unit",
            "c::bad",
            "case_passed",
        ),
        (
            receipt(
                cases=(
                    ("unit", (CaseResult(id="c::bad", status="failed", duration=None, message="failure"),)),
                )
            ),
            "unit",
            "c::bad",
            "not_assertion",
        ),
        (
            receipt(
                cases=(
                    (
                        "unit",
                        (
                            CaseResult(
                                id="c::bad", status="failed", duration=None, message="failure", assertion=True
                            ),
                        ),
                    ),
                    (
                        "other",
                        (
                            CaseResult(
                                id="x", status="failed", duration=None, message="failure", assertion=True
                            ),
                        ),
                    ),
                )
            ),
            "unit",
            "c::bad",
            "other_failed",
        ),
        (
            receipt(
                failures=(("unit", "exit_mismatch"),),
                cases=(
                    (
                        "unit",
                        (
                            CaseResult(
                                id="c::bad", status="failed", duration=None, message="failure", assertion=True
                            ),
                        ),
                    ),
                ),
            ),
            "unit",
            "c::bad",
            "not_run",
        ),
    ],
)
def test_prove_failure_reasons(receipt_value, suite, test_id, reason):
    result = prove_failure(receipt_value, suite=suite, test_id=test_id)
    assert result == ReproVerdict(accepted=False, reason=reason)


def test_prove_failure_accepts_only_the_assertion_case():
    value = receipt(
        cases=(
            (
                "unit",
                (CaseResult(id="c::bad", status="failed", duration=None, message="failure", assertion=True),),
            ),
        ),
        failures=(("unit", "tests_failed"),),
    )
    assert prove_failure(value, suite="unit", test_id="c::bad") == ReproVerdict(accepted=True, reason=None)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("test_a.py", True),
        ("src/a_test.py", True),
        ("src/a.spec.ts", True),
        ("tests/helper.py", True),
        ("src/conftest.py", False),
        ("src/__init__.py", False),
        ("vite.config.ts", False),
        ("package.json", False),
        ("pytest.ini", False),
    ],
)
def test_is_test_path(path, expected):
    assert is_test_path(path) is expected


def test_repro_patch_scope_rules(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    base = commit(repo, {"src/app.py": b"old\n", "tests/test_app.py": b"old\n"})
    cases = [
        ({"tests/test_new.py": b"new\n"}, None, "test_new.py"),
        ({"src/new.py": b"new\n"}, "scope_violation", "new.py"),
        ({"tests/test_app.py": b"changed\n"}, "scope_violation", "test_app.py"),
        ({"src/app.py": None}, "scope_violation", "app.py"),
        ({"tests/link.py": "target"}, "scope_violation", "link.py"),
        ({"tests/run.py": b"new\n"}, "scope_violation", "run.py"),
        ({"conftest.py": b"new\n"}, "scope_violation", "conftest.py"),
    ]
    for index, (changes, expected, name) in enumerate(cases):
        files = {"src/app.py": b"old\n", "tests/test_app.py": b"old\n"}
        for path, content in changes.items():
            if content is None:
                files.pop(path, None)
            else:
                files[path] = content
        test_sha = commit(repo, files, base)
        if index == 5:
            (repo / "tests/run.py").chmod(0o755)
            git(repo, "update-index", "--add", "--chmod=+x", "tests/run.py")
            test_sha = git(repo, "commit", "-qm", "executable") or git(repo, "rev-parse", "HEAD")
        assert (
            repro_patch_problem(
                repo, base, test_sha, test_file=f"tests/{name}" if index in (0, 2, 4, 5) else name
            )
            == expected
        ), index


def test_file_digests_and_missing_path(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    sha = commit(repo, {"tests/test_a.py": b"content\n"})
    assert file_digests(repo, sha, ("tests/test_a.py",)) == {
        "tests/test_a.py": hashlib.sha256(b"content\n").hexdigest()
    }
    with pytest.raises(DeliveryRejected, match="path_invalid"):
        file_digests(repo, sha, ("missing.py",))
