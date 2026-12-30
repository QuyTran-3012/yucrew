"""Quyết định giữ duyệt khi nhánh đích đổi."""

from datetime import datetime
from pathlib import Path
from typing import Literal

from aegisflow.context.globs import matches
from aegisflow.contracts.base import Contract
from aegisflow.contracts.entities import ApprovalCarryover
from aegisflow.delivery.candidate import Checkpoint, DeliveryRejected, assemble
from aegisflow.delivery.git import GitFailed, run_git


class Impact(Contract):
    allowed: tuple[str, ...]
    read: tuple[str, ...]
    rules: tuple[str, ...]


class BaseDecision(Contract):
    outcome: Literal["carry", "replan", "stale"]
    reason: str | None
    changed_paths: tuple[str, ...]
    overlap: tuple[str, ...]
    patch_applies: bool | None


def sensitive_class(path: str) -> Literal["migration", "dependencies", "tooling"] | None:
    """Phân loại file có thể làm hỏng giả định của plan."""
    lower = path.lower()
    parts = lower.split("/")
    name = parts[-1]
    if any(part in {"migrations", "alembic", "prisma"} for part in parts):
        return "migration"
    if name in {
        "package.json",
        "package-lock.json",
        "pnpm-lock.yaml",
        "yarn.lock",
        "bun.lock",
        "pyproject.toml",
        "uv.lock",
        "poetry.lock",
        "pipfile",
        "pipfile.lock",
        "go.mod",
        "go.sum",
        "cargo.toml",
        "cargo.lock",
        "gemfile",
        "gemfile.lock",
        "composer.json",
        "composer.lock",
    }:
        return "dependencies"
    if name in {
        "setup.cfg",
        "tox.ini",
        "pytest.ini",
        "conftest.py",
        "makefile",
        ".npmrc",
        ".nvmrc",
        ".tool-versions",
        ".gitlab-ci.yml",
        "agents.md",
        "claude.md",
    }:
        return "tooling"
    if name.startswith("requirements") and name.endswith(".txt"):
        return "dependencies"
    if name == "dockerfile" or name.startswith("dockerfile."):
        return "tooling"
    if name.startswith(("compose.", "docker-compose.")) and name.endswith((".yml", ".yaml")):
        return "tooling"
    if name.startswith("tsconfig") and name.endswith(".json"):
        return "tooling"
    if name.endswith(
        (
            ".config.js",
            ".config.cjs",
            ".config.mjs",
            ".config.ts",
            ".config.cts",
            ".config.mts",
            ".config.json",
        )
    ):
        return "tooling"
    return "tooling" if ".github" in parts or ".claude" in parts else None


def sensitive(path: str) -> bool:
    """Nhận diện file có thể làm hỏng giả định của plan."""
    return sensitive_class(path) is not None


def changed_paths(repo: Path, old: str, new: str) -> tuple[str, ...]:
    """Trả về cả hai đầu của rename bằng cách tắt rename detection."""
    raw = run_git(repo, "diff-tree", "-r", "-z", "--raw", "--no-renames", old, new, "--")
    paths: set[str] = set()
    records = raw.split(b"\0")
    for index in range(0, len(records) - 1, 2):
        if not records[index]:
            continue
        path = records[index + 1]
        try:
            paths.add(path.decode("utf-8"))
        except UnicodeDecodeError:
            raise DeliveryRejected("path_invalid") from None
    return tuple(sorted(paths))


def _revision_exists(repo: Path, revision: str) -> bool:
    if not repo.is_dir():
        raise GitFailed("git_failed")
    try:
        run_git(repo, "rev-parse", "--verify", revision + "^{commit}", max_bytes=128)
    except GitFailed as exc:
        if exc.code != "git_failed":
            raise
        return False
    return True


def _stale(repo: Path, old: str, new: str) -> tuple[str, tuple[str, ...]]:
    if not _revision_exists(repo, old) or not _revision_exists(repo, new):
        return "diff_unavailable", ()
    try:
        paths = changed_paths(repo, old, new)
    except (DeliveryRejected, GitFailed):
        return "diff_unavailable", ()
    try:
        run_git(repo, "merge-base", "--is-ancestor", old, new, max_bytes=128)
    except GitFailed as exc:
        if exc.code != "git_failed":
            raise
        return "history_rewritten", paths
    return "", paths


def assess_base(
    repo: Path,
    old_base: str,
    new_base: str,
    *,
    impact: Impact | None,
    refactor_ui: bool,
    checkpoints: tuple[Checkpoint, ...],
    message: str,
    at: datetime,
) -> BaseDecision:
    if old_base == new_base:
        raise ValueError("base_unchanged")
    reason, paths = _stale(repo, old_base, new_base)
    if reason:
        return BaseDecision(
            outcome="stale", reason=reason, changed_paths=paths, overlap=(), patch_applies=None
        )

    if impact is None:
        return BaseDecision(
            outcome="replan", reason="impact_unknown", changed_paths=paths, overlap=(), patch_applies=None
        )

    overlap = tuple(
        path
        for path in paths
        if sensitive(path)
        or path in impact.read
        or path in impact.rules
        or any(matches(path, pattern) for pattern in impact.allowed)
    )
    if overlap:
        return BaseDecision(
            outcome="replan", reason="overlap", changed_paths=paths, overlap=overlap, patch_applies=None
        )
    if refactor_ui:
        return BaseDecision(
            outcome="replan", reason="refactor_ui", changed_paths=paths, overlap=(), patch_applies=None
        )

    try:
        assemble(
            repo,
            new_base,
            checkpoints,
            tuple(checkpoint.task_key for checkpoint in checkpoints),
            message=message,
            at=at,
        )
    except GitFailed as exc:
        if exc.code == "patch_conflict":
            return BaseDecision(
                outcome="replan",
                reason="patch_conflict",
                changed_paths=paths,
                overlap=(),
                patch_applies=False,
            )
        raise
    except DeliveryRejected as exc:
        if exc.code == "empty_candidate":
            return BaseDecision(
                outcome="replan",
                reason="already_applied",
                changed_paths=paths,
                overlap=(),
                patch_applies=False,
            )
        if exc.code == "scope_violation":
            return BaseDecision(
                outcome="replan", reason="scope", changed_paths=paths, overlap=(), patch_applies=False
            )
        raise
    return BaseDecision(outcome="carry", reason=None, changed_paths=paths, overlap=(), patch_applies=True)


RULE_VERSION = "base-1"


def carryover_of(
    decision: BaseDecision,
    *,
    approval_id: str,
    gate: Literal["plan", "design"],
    from_base: str,
    to_base: str,
) -> ApprovalCarryover:
    if decision.outcome != "carry" or decision.overlap or decision.patch_applies is not True:
        raise ValueError("carryover_not_allowed")
    return ApprovalCarryover(
        approval_id=approval_id,
        gate=gate,
        from_base_sha=from_base,
        to_base_sha=to_base,
        changed_paths=decision.changed_paths,
        rule_version=RULE_VERSION,
        overlap=decision.overlap,
        patch_applies=True,
        refactor_ui=False,
    )
