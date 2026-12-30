"""Kiểm tra phạm vi thay đổi cây Git."""

from pathlib import Path
from typing import Literal

from aegisflow.context.globs import matches
from aegisflow.context.source_tree import is_protected
from aegisflow.contracts.base import Contract, FrozenMap
from aegisflow.delivery.git import run_git


class TaskGrant(Contract):
    key: str
    allowed_files: tuple[str, ...]


class Change(Contract):
    path: str
    kind: Literal["added", "deleted", "modified", "mode", "type"]
    old_mode: str | None
    new_mode: str | None


class ScopeReport(Contract):
    changes: tuple[Change, ...]
    outside: tuple[str, ...]
    forbidden: tuple[str, ...]
    owner: FrozenMap[str, tuple[str, ...]]


def compare_trees(repo: Path, before: str, after: str, grants: tuple[TaskGrant, ...]) -> ScopeReport:
    raw = run_git(repo, "diff-tree", "-r", "-z", "--raw", "--no-renames", before, after, "--")
    records = raw.split(b"\0")
    changes = []
    outside = []
    forbidden = []
    owner = {}
    for i in range(0, len(records) - 1, 2):
        if not records[i]:
            continue
        old, new, _old_oid, _new_oid, status = records[i].split()
        old = old.removeprefix(b":")
        raw_path = records[i + 1]
        try:
            path = raw_path.decode("utf-8")
            invalid = any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in path)
        except UnicodeDecodeError:
            path = raw_path.decode("utf-8", "backslashreplace")
            invalid = True
        old_mode = None if old == b"000000" else old.decode("ascii")
        new_mode = None if new == b"000000" else new.decode("ascii")
        kind: Literal["added", "deleted", "modified", "mode", "type"]
        if status == b"A":
            kind = "added"
        elif status == b"D":
            kind = "deleted"
        elif status == b"T":
            kind = "type"
        else:
            kind = "mode" if old != new else "modified"
        changes.append(Change(path=path, kind=kind, old_mode=old_mode, new_mode=new_mode))
        keys = tuple(sorted(g.key for g in grants if any(matches(path, p) for p in g.allowed_files)))
        owner[path] = keys
        if not keys:
            outside.append(path)
        if (
            invalid
            or is_protected(path)
            or any(m not in (None, "100644", "100755") for m in (old_mode, new_mode))
        ):
            forbidden.append(path)
    return ScopeReport(
        changes=tuple(changes), outside=tuple(outside), forbidden=tuple(forbidden), owner=owner
    )
