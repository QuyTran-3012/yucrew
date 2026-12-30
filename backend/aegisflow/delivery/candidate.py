"""Ghép checkpoint thành một commit."""

import hashlib
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path

from aegisflow.contracts.base import Contract
from aegisflow.delivery.git import apply_patch, commit_tree, run_git
from aegisflow.delivery.scope import TaskGrant, compare_trees


class DeliveryRejected(ValueError):
    def __init__(self, code: str, paths: tuple[str, ...] = ()):
        self.code = code
        self.paths = paths
        super().__init__(code)


class Checkpoint(Contract):
    task_key: str
    depends_on: tuple[str, ...]
    allowed_files: tuple[str, ...]
    patch: bytes
    patch_sha256: str


class Candidate(Contract):
    head_sha: str
    tree: str
    base_sha: str
    order: tuple[str, ...]
    changed_files: tuple[str, ...]


def dependency_order(dependencies: Mapping[str, tuple[str, ...]]) -> tuple[str, ...]:
    ordered: list[str] = []
    while len(ordered) < len(dependencies):
        ready = sorted(
            key for key, deps in dependencies.items() if key not in ordered and set(deps) <= set(ordered)
        )
        if not ready:
            raise DeliveryRejected("dependency_invalid")
        ordered.append(ready[0])
    return tuple(ordered)


def assemble(
    repo: Path,
    base_sha: str,
    checkpoints: tuple[Checkpoint, ...],
    required: tuple[str, ...],
    *,
    message: str,
    at: datetime,
    check_tree: Callable[[str], None] | None = None,
) -> Candidate:
    by_key = {c.task_key: c for c in checkpoints}
    if len(by_key) != len(checkpoints) or len(set(required)) != len(required) or set(by_key) != set(required):
        raise DeliveryRejected("checkpoint_missing")
    ordered = dependency_order({key: cp.depends_on for key, cp in by_key.items()})
    base_tree = run_git(repo, "rev-parse", base_sha + "^{tree}").decode("ascii").strip()
    tree = base_tree
    grants = []
    for key in ordered:
        cp = by_key[key]
        if hashlib.sha256(cp.patch).hexdigest() != cp.patch_sha256:
            raise DeliveryRejected("digest_mismatch")
        grant = TaskGrant(key=key, allowed_files=cp.allowed_files)
        grants.append(grant)
        next_tree = apply_patch(repo, tree, cp.patch)
        report = compare_trees(repo, tree, next_tree, (grant,))
        if report.outside or report.forbidden:
            raise DeliveryRejected("scope_violation", tuple(sorted(set(report.outside + report.forbidden))))
        if check_tree is not None:
            check_tree(next_tree)
        tree = next_tree
    report = compare_trees(repo, base_tree, tree, tuple(grants))
    if report.outside or report.forbidden:
        raise DeliveryRejected("scope_violation", tuple(sorted(set(report.outside + report.forbidden))))
    if tree == base_tree:
        raise DeliveryRejected("empty_candidate")
    head = commit_tree(repo, tree, base_sha, message=message, at=at)
    return Candidate(
        head_sha=head,
        tree=tree,
        base_sha=base_sha,
        order=tuple(ordered),
        changed_files=tuple(c.path for c in report.changes),
    )


def verify_candidate(repo: Path, candidate: Candidate, expected_tree: str) -> None:
    lines = run_git(repo, "rev-list", "--parents", "-n", "1", candidate.head_sha).decode("ascii").split()
    tree = run_git(repo, "rev-parse", candidate.head_sha + "^{tree}").decode("ascii").strip()
    if lines != [candidate.head_sha, candidate.base_sha] or tree != expected_tree or tree != candidate.tree:
        raise DeliveryRejected("tree_mismatch")
