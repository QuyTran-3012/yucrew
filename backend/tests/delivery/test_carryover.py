import hashlib
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from aegisflow.delivery.candidate import Checkpoint, assemble
from aegisflow.delivery.carryover import Impact, assess_base, carryover_of, changed_paths, sensitive
from aegisflow.delivery.git import run_git

NOW = datetime(2026, 12, 24, tzinfo=UTC)


def git(repo: Path, *args: str, data: bytes | None = None) -> bytes:
    env = {
        "PATH": os.environ["PATH"],
        "HOME": "/nonexistent",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "LC_ALL": "C",
    }
    return subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.attributesFile=/dev/null", *args],
        cwd=repo,
        env=env,
        input=data,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=30,
    ).stdout


@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "user.email", "test@localhost")
    (repo / "README.md").write_text("base\n")
    git(repo, "add", "--", "README.md")
    git(repo, "commit", "-qm", "base")
    return repo, git(repo, "rev-parse", "HEAD").decode().strip()


def commit(repo: Path, name: str, content: str) -> str:
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text(content)
    git(repo, "add", "--", name)
    git(repo, "commit", "-qm", name)
    return git(repo, "rev-parse", "HEAD").decode().strip()


def checkpoint(repo: Path, base: str, name: str, content: str, allowed: tuple[str, ...]) -> Checkpoint:
    before = repo.parent / "before"
    after = repo.parent / "after"
    before.mkdir(exist_ok=True)
    after.mkdir(exist_ok=True)
    (before / "README.md").write_text("base\n")
    (after / "README.md").write_text("base\n")
    (after / name).parent.mkdir(parents=True, exist_ok=True)
    (after / name).write_text(content)
    from aegisflow.runtime.diff import compute_diff

    patch = compute_diff(before, after, allowed_files=("**",)).patch
    return Checkpoint(
        task_key="task",
        depends_on=(),
        allowed_files=allowed,
        patch=patch,
        patch_sha256=hashlib.sha256(patch).hexdigest(),
    )


def test_p1_cases(repo: tuple[Path, str]) -> None:
    path, old = repo
    cases = (
        ("README outside scope", "README.md", "changed\n", ("src/**",), False, "carry"),
        ("allowed file", "src/app.py", "new\n", ("src/**",), False, "replan"),
        ("lockfile", "package-lock.json", "{}\n", ("src/**",), False, "replan"),
        ("refactor ui", "README.md", "changed again\n", ("src/**",), True, "replan"),
    )
    for _, name, content, allowed, refactor, outcome in cases:
        new = commit(path, name, content)
        decision = assess_base(
            path,
            old,
            new,
            impact=Impact(allowed=allowed, read=(), rules=()),
            refactor_ui=refactor,
            checkpoints=(checkpoint(path, new, "src/new.py", "new\n", ("src/**",)),)
            if outcome == "carry"
            else (),
            message="test",
            at=NOW,
        )
        assert decision.outcome == outcome
        old = new


def test_read_rule_and_pattern_overlap(repo: tuple[Path, str]) -> None:
    path, old = repo
    new = commit(path, "docs/AGENTS.md", "rule\n")
    decision = assess_base(
        path,
        old,
        new,
        impact=Impact(allowed=("src/**",), read=("README.md",), rules=("docs/AGENTS.md",)),
        refactor_ui=False,
        checkpoints=(),
        message="test",
        at=NOW,
    )
    assert decision.outcome == "replan" and decision.reason == "overlap"


def test_rename_old_scope_and_mode_are_changed_paths(repo: tuple[Path, str]) -> None:
    path, old = repo
    (path / "src").mkdir()
    git(path, "mv", "README.md", "src/README.md")
    git(path, "commit", "-qm", "rename")
    renamed = git(path, "rev-parse", "HEAD").decode().strip()
    assert changed_paths(path, old, renamed) == ("README.md", "src/README.md")
    (path / "src/README.md").chmod(0o755)
    git(path, "add", "--", "src/README.md")
    git(path, "commit", "-qm", "mode")
    mode = git(path, "rev-parse", "HEAD").decode().strip()
    assert changed_paths(path, renamed, mode) == ("src/README.md",)
    decision = assess_base(
        path,
        old,
        renamed,
        impact=Impact(allowed=("README.md",), read=(), rules=()),
        refactor_ui=False,
        checkpoints=(),
        message="test",
        at=NOW,
    )
    assert decision.reason == "overlap"


def test_conflict_and_already_applied(repo: tuple[Path, str]) -> None:
    path, old = repo
    new = commit(path, "README.md", "other\n")
    conflict = assess_base(
        path,
        old,
        new,
        impact=Impact(allowed=(), read=(), rules=()),
        refactor_ui=False,
        checkpoints=(checkpoint(path, old, "README.md", "task\n", ("README.md",)),),
        message="test",
        at=NOW,
    )
    assert conflict.outcome == "replan" and conflict.reason == "patch_conflict"
    empty = Checkpoint(
        task_key="task",
        depends_on=(),
        allowed_files=("**",),
        patch=b"",
        patch_sha256=hashlib.sha256(b"").hexdigest(),
    )
    applied = assess_base(
        path,
        old,
        new,
        impact=Impact(allowed=(), read=(), rules=()),
        refactor_ui=False,
        checkpoints=(empty,),
        message="test",
        at=NOW,
    )
    assert applied.reason == "already_applied"


def test_candidate_is_based_on_new_base(repo: tuple[Path, str]) -> None:
    path, old = repo
    new = commit(path, "README.md", "new base\n")
    cp = checkpoint(path, old, "src/new.py", "task\n", ("src/**",))
    candidate = assemble(path, new, (cp,), ("task",), message="test", at=NOW)
    assert candidate.base_sha == new
    assert run_git(path, "rev-list", "--parents", "-n", "1", candidate.head_sha).decode().split() == [
        candidate.head_sha,
        new,
    ]


def test_stale_and_carryover_round_trip(repo: tuple[Path, str]) -> None:
    path, old = repo
    new = commit(path, "README.md", "changed\n")
    decision = assess_base(
        path,
        old,
        new,
        impact=Impact(allowed=(), read=(), rules=()),
        refactor_ui=False,
        checkpoints=(checkpoint(path, new, "src/new.py", "new\n", ("src/**",)),),
        message="test",
        at=NOW,
    )
    assert decision.outcome == "carry" and decision.patch_applies is True
    carry = carryover_of(decision, approval_id="APR-1", gate="plan", from_base=old, to_base=new)
    assert carry.rule_version == "base-1" and carry.changed_paths == ("README.md",)
    with pytest.raises(ValueError, match="carryover_not_allowed"):
        carryover_of(
            decision.model_copy(update={"outcome": "replan"}),
            approval_id="APR-1",
            gate="plan",
            from_base=old,
            to_base=new,
        )
    assert (
        assess_base(
            path,
            new,
            old,
            impact=Impact(allowed=(), read=(), rules=()),
            refactor_ui=False,
            checkpoints=(),
            message="test",
            at=NOW,
        ).outcome
        == "stale"
    )
    assert (
        assess_base(
            path,
            old,
            "0" * 40,
            impact=Impact(allowed=(), read=(), rules=()),
            refactor_ui=False,
            checkpoints=(),
            message="test",
            at=NOW,
        ).outcome
        == "stale"
    )


@pytest.mark.parametrize(
    "name",
    ["PACKAGE.JSON", "Dockerfile", "x/tsconfig.prod.json", "a/MIGRATIONS/x.sql", ".GITHUB/workflows/ci.yml"],
)
def test_sensitive_is_case_insensitive(name: str) -> None:
    assert sensitive(name)


def test_changed_paths_rejects_invalid_utf8(repo: tuple[Path, str]) -> None:
    path, old = repo
    index = path.parent / "index"
    run_git(path, "read-tree", old, index=index)
    blob = run_git(path, "hash-object", "-w", "--stdin", input=b"x").strip()
    run_git(
        path,
        "update-index",
        "--add",
        "-z",
        "--index-info",
        input=b"100644 " + blob + b"\tx\xff\0",
        index=index,
    )
    tree = run_git(path, "write-tree", index=index).strip().decode()
    new = run_git(path, "commit-tree", tree, "-p", old, input=b"bad\n").strip().decode()
    with pytest.raises(ValueError, match="path_invalid"):
        changed_paths(path, old, new)
    decision = assess_base(
        path,
        old,
        new,
        impact=Impact(allowed=(), read=(), rules=()),
        refactor_ui=False,
        checkpoints=(),
        message="test",
        at=NOW,
    )
    assert (decision.outcome, decision.reason) == ("stale", "diff_unavailable")


def test_unknown_impact_replans_but_rewritten_history_stays_stale(repo: tuple[Path, str]) -> None:
    path, old = repo
    new = commit(path, "README.md", "new\n")
    decision = assess_base(
        path, old, new, impact=None, refactor_ui=False, checkpoints=(), message="test", at=NOW
    )
    assert decision.outcome == "replan"
    assert decision.reason == "impact_unknown"
    assert decision.changed_paths == ("README.md",)
    rewritten = assess_base(
        path, new, old, impact=None, refactor_ui=False, checkpoints=(), message="test", at=NOW
    )
    assert rewritten.outcome == "stale"
    assert rewritten.reason == "history_rewritten"
