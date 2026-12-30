"""So sánh template và cây project tại một commit."""

import hashlib
import json
import re
from collections.abc import Mapping
from typing import Literal, Protocol

from pydantic import ValidationError

from aegisflow.bootstrap.contracts import TemplateRegistry
from aegisflow.bootstrap.templates import TemplateError, render_old_template, render_tree
from aegisflow.context.source_tree import SourceRejected, SourceTree
from aegisflow.contracts.base import Contract, FrozenMap, Sha256, digest_of

RECORD = ".aegisflow/template.json"
MAX_RECORD = 1024 * 1024
Action = Literal["unchanged", "update", "add", "remove", "keep", "same", "conflict"]


class UpgradeError(ValueError):
    def __init__(self, code: str, names: tuple[str, ...] = ()):
        self.code = code
        self.names = names
        super().__init__(code)


class ProjectTree(Protocol):
    commit: str

    def paths(self) -> tuple[tuple[str, str], ...]: ...
    def read(self, path: str, max_bytes: int = 1024 * 1024) -> bytes: ...


class SourceTreeAdapter:
    def __init__(self, source: SourceTree):
        self.source = source
        self.commit = source.sha

    def paths(self) -> tuple[tuple[str, str], ...]:
        return tuple((entry.path, entry.kind) for entry in self.source.paths())

    def read(self, path: str, max_bytes: int = 1024 * 1024) -> bytes:
        return self.source.read(path, max_bytes)


class TemplateRecord(Contract):
    schema_version: Literal[1]
    template_id: str
    version: str
    options: FrozenMap[str, str | tuple[str, ...]]
    digest: Sha256
    files: FrozenMap[str, Sha256]


class UpgradeFile(Contract):
    path: str
    action: Action
    old_hash: Sha256 | None
    new_hash: Sha256 | None
    project_hash: Sha256 | None
    reason: str
    new_content: str | None


class UpgradePlan(Contract):
    commit: str
    files: tuple[UpgradeFile, ...]
    counts: FrozenMap[str, int]
    new_record: str
    record_hash: Sha256
    digest: Sha256


def _hash(value: bytes | None) -> str | None:
    return hashlib.sha256(value).hexdigest() if value is not None else None


def _version(value: str) -> tuple[int, ...]:
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", value):
        raise UpgradeError("record_invalid")
    return tuple(int(part) for part in value.split("."))


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_key")
        result[key] = value
    return result


def plan_upgrade(registry: TemplateRegistry, tree: ProjectTree, *, to_version: str) -> UpgradePlan:
    entries = dict(tree.paths())
    if RECORD not in entries:
        raise UpgradeError("not_from_template")
    try:
        raw = tree.read(RECORD, MAX_RECORD)
        if len(raw) > MAX_RECORD:
            raise ValueError()
        parsed = json.loads(raw, object_pairs_hook=_unique_pairs)
        if not isinstance(parsed, dict) or type(parsed.get("schema_version")) is not int:
            raise ValueError("invalid_schema")
        record = TemplateRecord.model_validate(parsed)
        versions = registry.templates[record.template_id]
        old = versions[record.version]
        old_tree = render_old_template(old, dict(record.options))
        expected = next(f.content for f in old_tree.files if f.path == RECORD)
        if parsed != json.loads(expected):
            raise ValueError()
    except (ValueError, KeyError, StopIteration, ValidationError, TemplateError):
        raise UpgradeError("record_invalid") from None
    try:
        new = versions[to_version]
    except KeyError:
        raise UpgradeError("version_missing") from None
    if new.status != "approved":
        raise UpgradeError("template_withdrawn")
    if _version(to_version) <= _version(record.version):
        raise UpgradeError("not_newer")
    missing = tuple(sorted(set(new.inputs) - set(record.options)))
    if missing:
        raise UpgradeError("options_needed", missing)
    try:
        new_tree = render_tree(new, dict(record.options))
    except TemplateError as exc:
        raise UpgradeError("options_invalid") from exc
    old_files = {f.path: f.content.encode() for f in old_tree.files if f.path != RECORD}
    new_files = {f.path: f.content.encode() for f in new_tree.files if f.path != RECORD}
    new_record = next(f.content for f in new_tree.files if f.path == RECORD)
    result = []
    for path in sorted(old_files.keys() | new_files.keys()):
        before, after = old_files.get(path), new_files.get(path)
        kind = entries.get(path)
        unreadable = False
        try:
            current = tree.read(path) if kind == "file" else None
        except SourceRejected:  # quá lớn hoặc nhị phân: chắc chắn không còn là file của template
            current, unreadable = None, True
        obstruction = any(
            (p.casefold() == path.casefold() and p != path)
            or (p.casefold().startswith(path.casefold() + "/"))
            or (path.casefold().startswith(p.casefold() + "/"))
            for p in entries
        ) or (kind is not None and kind != "file")
        if obstruction:
            action: Action = "conflict"
            reason = "path_obstructed"
        elif unreadable:
            action, reason = ("keep" if before == after else "conflict"), "project_unreadable"
        elif current == before == after:
            action, reason = "unchanged", "unchanged"
        elif current == after:
            action, reason = "same", "already_current"
        elif current == before:
            action = "add" if before is None else "remove" if after is None else "update"
            reason = "template_changed"
        elif before == after:
            action, reason = "keep", "project_changed"
        else:
            action, reason = "conflict", "both_changed"
        result.append(
            UpgradeFile(
                path=path,
                action=action,
                old_hash=_hash(before),
                new_hash=_hash(after),
                project_hash=_hash(current),
                reason=reason,
                new_content=after.decode() if after is not None else None,
            )
        )
    counts = {
        a: sum(f.action == a for f in result)
        for a in ("unchanged", "update", "add", "remove", "keep", "same", "conflict")
    }
    draft = UpgradePlan(
        commit=tree.commit,
        files=tuple(result),
        counts=counts,
        new_record=new_record,
        record_hash=hashlib.sha256(raw).hexdigest(),
        digest="0" * 64,
    )
    return draft.model_copy(update={"digest": digest_of(draft, {"digest"})})


def apply_upgrade(
    plan: UpgradePlan, tree: ProjectTree, *, resolved_conflicts: set[str] | frozenset[str] = frozenset()
) -> Mapping[str, bytes | None]:
    conflicts = {f.path for f in plan.files if f.action == "conflict"}
    if not conflicts.issubset(resolved_conflicts):
        raise UpgradeError("conflicts_open")
    if tree.commit != plan.commit or digest_of(plan, {"digest"}) != plan.digest:
        raise UpgradeError("plan_invalid")
    if _hash(tree.read(RECORD, MAX_RECORD)) != plan.record_hash:
        raise UpgradeError("plan_invalid")
    changes: dict[str, bytes | None] = {}
    entries = dict(tree.paths())
    for f in plan.files:
        if f.action in {"update", "add", "remove"}:
            current = tree.read(f.path) if entries.get(f.path) == "file" else None
            if _hash(current) != f.project_hash:
                raise UpgradeError("plan_invalid")
            changes[f.path] = f.new_content.encode() if f.new_content is not None else None
    changes[RECORD] = plan.new_record.encode()
    return changes
