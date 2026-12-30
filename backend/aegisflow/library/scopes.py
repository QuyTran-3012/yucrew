"""Đề xuất stack từ nội dung của commit, không thực thi repository."""

import fnmatch
import json
import re
import tomllib
from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Any

from aegisflow.api.secret_filter import find_secrets
from aegisflow.context.source_tree import SourceTree
from aegisflow.contracts.base import Contract, FrozenMap
from aegisflow.contracts.library import LibraryBinding, LibraryScope, LibraryStack
from aegisflow.library import lockfiles


class ProposedScope(Contract):
    path: str
    stack_id: str | None
    versions: FrozenMap[str, str]
    unknown: FrozenMap[str, str]
    reason: str | None = None


class ScopeProposal(Contract):
    entries: tuple[ProposedScope, ...]
    omitted: int


_EXACT = re.compile(r"[0-9]+(?:\.[0-9]+){0,2}(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?\Z")
_SOURCE = re.compile(r"^(?:workspace:|file:|link:|git(?:\+|:|@)|github:|https?:|/|\.\.?/)", re.I)
_NAMES = {
    "next": "next",
    "react": "react",
    "typescript": "typescript",
    "nestjs": "@nestjs/core",
    "vue": "vue",
    "playwright": "@playwright/test",
}


def _exact(value: object) -> str | None:
    return value if isinstance(value, str) and len(value) <= 100 and _EXACT.fullmatch(value) else None


def matches_versions(versions: Mapping[str, str], conditions: Mapping[str, str]) -> bool:
    for name, condition in conditions.items():
        value = versions.get(name)
        if _exact(value) is None or _exact(condition) is None:
            return False
        assert value is not None
        if "-" in value or "-" in condition or "+" in value or "+" in condition:
            if value != condition:
                return False
        elif value.split(".")[: len(condition.split("."))] != condition.split("."):
            return False
    return True


def scopes_for_path(path: str, binding: LibraryBinding) -> tuple[LibraryScope, ...]:
    for folder in _parents(path):
        if found := tuple(s for s in binding.scopes if s.path == folder):
            return found
    return ()


def _parents(folder: str) -> tuple[str, ...]:
    p = PurePosixPath(folder)
    return tuple(str(x) for x in (p, *p.parents))


def _join(folder: str, name: str) -> str:
    return str(PurePosixPath(folder) / name)


def _parse(blob: bytes, toml: bool = False) -> dict[str, Any]:
    if find_secrets(blob):
        raise ValueError
    obj = tomllib.loads(blob.decode()) if toml else json.loads(blob)
    if not isinstance(obj, dict):
        raise ValueError
    return obj


def _declarations(obj: dict[str, Any], python: bool) -> dict[str, tuple[str, str]]:
    if python:
        return {}
    result: dict[str, tuple[str, str]] = {}
    for section in ("peerDependencies", "optionalDependencies", "devDependencies", "dependencies"):
        values = obj.get(section, {})
        if not isinstance(values, dict):
            raise ValueError
        for name, value in values.items():
            if not isinstance(name, str) or not isinstance(value, str):
                raise ValueError
            result[name] = (value, section)
    return result


def _lock(folder: str, blobs: Mapping[str, bytes], paths: set[str]) -> tuple[dict[str, Any] | None, str, str]:
    for parent in _parents(folder):
        for filename in ("package-lock.json", "pnpm-lock.yaml", "yarn.lock", "bun.lock", "bun.lockb"):
            path = _join(parent, filename)
            if path not in paths:
                continue
            if filename != "package-lock.json":
                return None, parent, "other_lock"
            try:
                lock = _parse(blobs[path])
                packages = lock.get("packages")
                if lock.get("lockfileVersion") not in (2, 3) or not isinstance(packages, dict):
                    raise ValueError
                relative = str(PurePosixPath(folder).relative_to(parent))
                if parent != folder:
                    workspace_root = packages.get("")
                    workspaces = (
                        workspace_root.get("workspaces", []) if isinstance(workspace_root, dict) else []
                    )
                    if isinstance(workspaces, dict):
                        workspaces = workspaces.get("packages", [])
                    if (
                        relative not in packages
                        or not isinstance(workspaces, list)
                        or not any(
                            isinstance(p, str)
                            and fnmatch.fnmatchcase(relative, p.removeprefix("./").rstrip("/"))
                            for p in workspaces
                        )
                    ):
                        continue
                return lock, parent, ""
            except (KeyError, ValueError, UnicodeError, TypeError, RecursionError):
                return None, parent, "unreadable_lock"
    return None, folder, "no_lock"


def _version_for(
    name: str,
    declaration: tuple[str, str] | None,
    folder: str,
    lock: dict[str, Any] | None,
    root: str,
    reason: str,
) -> tuple[str | None, str | None]:
    if declaration and declaration[1] == "peerDependencies":
        return None, "peer_version_ambiguous"
    if declaration and _SOURCE.search(declaration[0]):
        return None, "external_source"
    if lock is None:
        return None, reason
    packages = lock["packages"]
    relative = str(PurePosixPath(folder).relative_to(root))
    key = "" if relative == "." else relative
    record = packages.get(key)
    if not isinstance(record, dict):
        return None, "stale_lock"
    if declaration:
        section = record.get(declaration[1], {})
        if not isinstance(section, dict) or section.get(name) != declaration[0]:
            return None, "stale_lock"
    for parent in _parents(relative):
        entry = packages.get(_join(parent, "node_modules/" + name))
        if entry is None:
            continue
        if not isinstance(entry, dict):
            return None, "unreadable_lock"
        # Registry riêng vẫn cho phiên bản đúng; link, git, file và bí danh npm thì không.
        resolved = entry.get("resolved")
        if (
            entry.get("link")
            or entry.get("name", name) != name
            or (isinstance(resolved, str) and not resolved.startswith(("https://", "http://")))
        ):
            return None, "external_source"
        version = _exact(entry.get("version"))
        return (version, None) if version else (None, "invalid_version")
    return None, "package_missing"


def propose_scopes(tree: SourceTree, stacks: tuple[LibraryStack, ...]) -> ScopeProposal:
    names = {
        "package.json",
        "pyproject.toml",
        "requirements.txt",
        "uv.lock",
        "poetry.lock",
        ".python-version",
        "Cargo.toml",
        "Cargo.lock",
        "rust-toolchain.toml",
        "rust-toolchain",
        "package-lock.json",
        "pnpm-lock.yaml",
        "yarn.lock",
        "bun.lock",
        "bun.lockb",
        ".nvmrc",
        ".node-version",
    }
    # Thư mục nông trước, để khi vượt giới hạn vẫn còn lock ở gốc.
    candidates = sorted(
        (
            e.path
            for e in tree.paths()
            if PurePosixPath(e.path).name in names and "node_modules" not in e.path.split("/")
        ),
        key=lambda path: (path.count("/"), path),
    )
    selected = tuple(candidates[:200])
    blobs, _ = tree.read_many(selected, 4 * 1024 * 1024)
    paths = set(selected)
    by_id = {s.id: s for s in stacks}
    entries: list[ProposedScope] = []
    for path in selected:
        filename = PurePosixPath(path).name
        if filename not in ("package.json", "pyproject.toml", "requirements.txt", "Cargo.toml"):
            continue
        folder = str(PurePosixPath(path).parent)
        if filename == "requirements.txt" and _join(folder, "pyproject.toml") in paths:
            continue
        kind = "node" if filename == "package.json" else "rust" if filename == "Cargo.toml" else "python"
        try:
            if kind == "node":
                obj = _parse(blobs[path])
                deps = _declarations(obj, False)
            else:
                text = lockfiles.read(path, blobs)
                obj = {} if filename == "requirements.txt" else _parse(blobs[path], True)
                deps = {
                    k: (v, kind)
                    for k, v in lockfiles.declarations(filename, obj, text, folder, blobs, paths).items()
                }
        except (KeyError, ValueError, UnicodeError, TypeError, RecursionError):
            entries.append(
                ProposedScope(
                    path=folder, stack_id=None, versions={}, unknown={}, reason="unreadable_manifest"
                )
            )
            continue
        found = {
            s.id
            for s in stacks
            if any((p.lower() if kind == "node" else lockfiles.norm(p)) in deps for p in s.detect_packages)
        }
        if kind == "python" and "python" in by_id:
            found.add("python")
        if kind == "rust" and "rust" in by_id and any(k in obj for k in ("package", "workspace")):
            found.add("rust")
        scripts = obj.get("scripts", {})
        if obj.get("bin") or (
            isinstance(scripts, dict)
            and isinstance(scripts.get("start"), str)
            and scripts["start"].startswith("node ")
        ):
            if "nodejs" in by_id:
                found.add("nodejs")
        pending = list(found)
        while pending:
            stack = by_id[pending.pop()]
            for required in stack.requires:
                if required in by_id and required not in found:
                    found.add(required)
                    pending.append(required)
        lock, root, reason = _lock(folder, blobs, paths)
        for stack_id in sorted(found):
            versions: dict[str, str] = {}
            unknown: dict[str, str] = {}
            for technology in by_id[stack_id].supports:
                version: str | None = None
                why: str | None = None
                if technology == "postgresql":
                    why = "server_version_unknown"
                elif technology == kind and kind in ("python", "rust"):
                    version, why = lockfiles.tool_version(folder, kind, obj, blobs, paths, _exact)
                elif technology == "node":
                    why = "node_version_unknown"
                    for parent in _parents(folder):
                        marker = next(
                            (p for n in (".nvmrc", ".node-version") if (p := _join(parent, n)) in paths), None
                        )
                        if marker:
                            try:
                                version = _exact(blobs[marker].decode().strip().removeprefix("v"))
                            except (KeyError, UnicodeError):
                                pass
                            break
                else:
                    package = _NAMES.get(technology, technology)
                    if kind == "node":
                        version, why = _version_for(package, deps.get(package), folder, lock, root, reason)
                    else:
                        declaration = deps.get(lockfiles.norm(package))
                        project = obj.get("project" if kind == "python" else "package", {})
                        root_name = project.get("name") if isinstance(project, dict) else None
                        version, why = lockfiles.lock_version(
                            package,
                            declaration[0] if declaration else None,
                            folder,
                            kind,
                            blobs,
                            paths,
                            _exact,
                            root_name if isinstance(root_name, str) else None,
                            filename == "requirements.txt",
                        )
                if version:
                    versions[technology] = version
                else:
                    unknown[technology] = why or "invalid_version"
            entries.append(ProposedScope(path=folder, stack_id=stack_id, versions=versions, unknown=unknown))
    # package.json và pyproject.toml cùng thư mục có thể cùng chỉ ra một stack.
    unique: dict[tuple[str, str], ProposedScope] = {}
    for e in entries:
        key = (e.path, e.stack_id or "")
        if key not in unique:
            unique[key] = e
    return ScopeProposal(
        entries=tuple(unique[key] for key in sorted(unique)),
        omitted=max(0, len(candidates) - len(selected)),
    )
