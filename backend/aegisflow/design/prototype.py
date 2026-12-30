"""Kiểm tra phạm vi bản thử trên cây Git."""

from datetime import datetime
from pathlib import Path

from aegisflow.contracts.artifacts import Plan, Prototype
from aegisflow.delivery.carryover import sensitive
from aegisflow.delivery.git import apply_patch, commit_tree, keep, run_git
from aegisflow.delivery.scope import compare_trees
from aegisflow.design.ui_config import UiConfig


def _limited(items: list[str]) -> tuple[str, ...]:
    return tuple(items if len(items) <= 50 else items[:49] + [f"{len(items) - 49} more"])


def _matches(path: str, patterns: tuple[str, ...]) -> bool:
    return any(path.startswith(item) if item.endswith("/") else path == item for item in patterns)


def prototype_scope(plan: Plan, config: UiConfig | None) -> tuple[str, ...]:
    """Bản thử không thuộc task nào và không đi vào code cuối.

    Được sửa file của các task giao diện, của những task chúng cần, và file xem thử đã khai.
    """
    tasks = {task.key: task for task in plan.tasks}
    wanted: list[str] = []
    pending = [task.key for task in plan.tasks if task.ui is not None]
    while pending:
        key = pending.pop(0)
        if key in tasks and key not in wanted:
            wanted.append(key)
            pending.extend(tasks[key].depends_on)
    patterns = [path for key in wanted for path in tasks[key].allowed_files]
    preview = config.preview_files if config is not None else ()
    patterns += [f"{path}**" if path.endswith("/") else path for path in preview]
    return tuple(dict.fromkeys(patterns))


def prototype_problems(
    clone: Path, base_sha: str, tree: str, prototype: Prototype, config: UiConfig
) -> tuple[str, ...]:
    report = compare_trees(clone, base_sha, tree, ())
    changed = {change.path for change in report.changes}
    base_paths = {
        path.decode("utf-8", "backslashreplace")
        for path in run_git(clone, "ls-tree", "-r", "-z", "--name-only", base_sha).split(b"\0")
        if path
    }
    declared = set(prototype.preview_only_files)
    problems = []
    for path in declared:
        if not _matches(path, config.preview_files):
            problems.append(f"preview_not_listed: {path}")
        if path in base_paths:
            problems.append(f"preview_not_new: {path}")
        if path not in changed:
            problems.append(f"preview_not_changed: {path}")
    for path in changed:
        if _matches(path, config.preview_files) and path not in declared:
            problems.append(f"preview_undeclared: {path}")
        if (
            path in report.forbidden
            or sensitive(path)
            or path.startswith(("config/ui/", "workflows/", ".github/"))
        ):
            problems.append(f"protected_file: {path}")
    return _limited(sorted(problems))


def prototype_commit(
    clone: Path, base_sha: str, patch: bytes, *, request_id: str, at: datetime
) -> tuple[str, str]:
    tree = apply_patch(clone, base_sha, patch)
    commit = commit_tree(clone, tree, base_sha, message="AegisFlow prototype", at=at)
    keep(clone, f"refs/aegisflow/{request_id}/prototype", commit)
    return commit, tree
