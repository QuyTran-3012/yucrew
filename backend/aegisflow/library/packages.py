"""Phân loại gói từ manifest và bản Library đã ghim."""

import posixpath
import re
from collections.abc import Mapping
from hashlib import sha1
from pathlib import PurePosixPath

from aegisflow.context.projection import mask_secrets
from aegisflow.context.source_tree import SourceTree
from aegisflow.context.stack import _python_deps
from aegisflow.contracts.artifacts import ArtifactError
from aegisflow.contracts.library import LibraryStack
from aegisflow.library import lockfiles
from aegisflow.library.configuration import PROFILES
from aegisflow.library.scopes import _NAMES, _declarations, _parse

Package = tuple[str, str]
_ERRORS = (KeyError, ValueError, UnicodeError, TypeError, RecursionError)
_RUNTIMES = frozenset({"node", "python", "rust", "postgresql"})


class PackageRejected(ArtifactError):
    def __init__(self, code: str, paths: tuple[str, ...]):
        self.paths = tuple(mask_secrets(p.encode()).decode()[:200] for p in paths[:20])
        super().__init__(code)


def normal(ecosystem: str, name: str) -> str:
    if not re.fullmatch(r"(?:@[A-Za-z0-9._-]+/)?[A-Za-z0-9._-]+", name):
        raise ValueError
    if ecosystem == "pypi":
        return lockfiles.norm(name)
    if ecosystem == "cargo":
        return name.lower().replace("_", "-")
    return name.lower()


def ecosystem(path: str) -> str | None:
    filename = PurePosixPath(path).name
    if filename == "package.json":
        return "npm"
    if filename == "pyproject.toml" or re.fullmatch(r"requirements[^/]*\.txt", filename):
        return "pypi"
    return "cargo" if filename == "Cargo.toml" else None


def _inside(folder: str, path: object) -> bool:
    if not isinstance(path, str) or not path or any(c in path for c in ("\\", "%", "\0")):
        return False
    if path.startswith(("/", "~")) or re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", path):
        return False
    resolved = posixpath.normpath(posixpath.join(folder, path))
    return resolved != ".." and not resolved.startswith("../")


def _local_value(folder: str, value: object, *, workspace: bool = False) -> bool:
    if not isinstance(value, dict) or any(key in value for key in ("git", "url")):
        return False
    if "path" in value:
        return _inside(folder, value["path"])
    return workspace and value.get("workspace") is True


def _local_packages(path: str, kind: str, obj: dict, blobs: Mapping[str, bytes]) -> set[str]:
    folder = str(PurePosixPath(path).parent)
    local: set[str] = set()
    external: set[str] = set()

    def record(name: str, is_local: bool) -> None:
        (local if is_local else external).add(normal(kind, name))

    if kind == "npm":
        for section in ("peerDependencies", "optionalDependencies", "devDependencies", "dependencies"):
            for name, (spec, _) in _declarations({section: obj.get(section, {})}, False).items():
                prefix, separator, target = spec.partition(":")
                inside = False
                if separator and prefix in {"workspace", "file", "link"}:
                    inside = prefix == "workspace" and bool(
                        re.fullmatch(r"(?:[*^~]|[~^]?\d+(?:\.\d+){0,2}(?:[-+][0-9A-Za-z.-]+)?)", target)
                    )
                    inside = inside or _inside(folder, target)
                record(name, inside)
    elif kind == "pypi":
        tool = obj.get("tool", {})
        if not isinstance(tool, dict):
            raise ValueError
        poetry = tool.get("poetry", {})
        uv = tool.get("uv", {})
        if not isinstance(poetry, dict) or not isinstance(uv, dict):
            raise ValueError
        sources = uv.get("sources", {})
        if not isinstance(sources, dict):
            raise ValueError
        sections = [poetry.get("dependencies", {})]
        groups = poetry.get("group", {})
        if not isinstance(groups, dict):
            raise ValueError
        sections += [group.get("dependencies", {}) for group in groups.values() if isinstance(group, dict)]
        for section in sections:
            if not isinstance(section, dict):
                raise ValueError
            for name, value in section.items():
                record(name, _local_value(folder, value))
        for name, spec, _ in _python_deps(obj):
            if "@" in spec or "://" in spec:
                record(name, False)
        for name, value in sources.items():
            variants = value if isinstance(value, list) else [value]
            record(name, bool(variants) and all(_local_value(folder, v, workspace=True) for v in variants))
    else:
        workspace = {}
        workspace_folder = folder
        for parent in lockfiles.parents(folder):
            candidate = str(PurePosixPath(parent) / "Cargo.toml")
            if candidate in blobs:
                root = lockfiles.toml(candidate, blobs).get("workspace", {})
                if isinstance(root, dict) and isinstance(root.get("dependencies"), dict):
                    workspace, workspace_folder = root["dependencies"], parent
                    break
        sections = [obj]
        targets = obj.get("target", {})
        if isinstance(targets, dict):
            sections.extend(targets.values())
        if workspace:
            sections.append({"dependencies": workspace})
        for section in sections:
            if not isinstance(section, dict):
                raise ValueError
            for key in ("dependencies", "dev-dependencies", "build-dependencies"):
                values = section.get(key, {})
                if not isinstance(values, dict):
                    raise ValueError
                for name, value in values.items():
                    source_folder = workspace_folder if values is workspace else folder
                    if isinstance(value, dict) and value.get("workspace") is True:
                        value = workspace.get(name)
                        source_folder = workspace_folder
                    actual = value.get("package", name) if isinstance(value, dict) else name
                    record(actual, _local_value(source_folder, value))
    return local - external


def manifest_packages(path: str, blobs: Mapping[str, bytes], *, include_local: bool = True) -> set[str]:
    kind = ecosystem(path)
    if kind is None:
        return set()
    filename = PurePosixPath(path).name
    if kind == "npm":
        obj = _parse(blobs[path])
        return {normal(kind, name) for name in _declarations(obj, False)} - (
            set() if include_local else _local_packages(path, kind, obj, blobs)
        )
    text = lockfiles.read(path, blobs)
    requirement = filename.startswith("requirements")
    obj = {} if requirement else _parse(blobs[path], True)
    names = lockfiles.declarations(
        "requirements.txt" if requirement else filename,
        obj,
        text,
        str(PurePosixPath(path).parent),
        blobs,
        set(blobs),
        normalize=lambda name: normal(kind, name),
    )
    if kind == "cargo":
        names = dict(names)
        workspace = obj.get("workspace", {})
        targets = obj.get("target", {})
        if not isinstance(workspace, dict) or not isinstance(targets, dict):
            raise ValueError
        sections = [{"dependencies": workspace.get("dependencies", {})}, *targets.values()]
        for section in sections:
            if not isinstance(section, dict):
                raise ValueError
            names.update(
                lockfiles.declarations(
                    filename,
                    section,
                    text,
                    str(PurePosixPath(path).parent),
                    blobs,
                    set(blobs),
                    normalize=lambda name: normal(kind, name),
                )
            )
    return {normal(kind, name) for name in names} - (
        set() if include_local else _local_packages(path, kind, obj, blobs)
    )


def existing_packages(blobs: Mapping[str, bytes]) -> set[Package]:
    result = set()
    for path in blobs:
        if (kind := ecosystem(path)) is not None:
            try:
                result.update((kind, name) for name in manifest_packages(path, blobs))
            except _ERRORS:
                continue
    return result


def package_versions(stacks: tuple[LibraryStack, ...]) -> dict[Package, str | None]:
    result: dict[Package, str | None] = {}
    for stack in stacks:
        kind = (
            "pypi"
            if stack.id in {"python", "fastapi", "sqlalchemy"}
            else "cargo"
            if stack.id == "rust"
            else "npm"
        )
        profile = PROFILES.get(stack.id, {})
        for name in (*stack.detect_packages, *profile):
            # Stack PostgreSQL dùng được từ cả Node và Python.
            package_kind = "pypi" if stack.id == "postgresql" and name in {"psycopg", "asyncpg"} else kind
            result[(package_kind, normal(package_kind, name))] = profile.get(name)
        for name, version in stack.supports.items():
            if name not in _RUNTIMES:
                package = _NAMES.get(name, name)
                result[(kind, normal(kind, package))] = version
                if name == "playwright":
                    result[(kind, normal(kind, name))] = version
    return result


def known_packages(stacks: tuple[LibraryStack, ...]) -> set[Package]:
    return set(package_versions(stacks))


def manifests(
    tree: SourceTree, *, strict: bool = False, unchanged: frozenset[str] = frozenset()
) -> dict[str, bytes]:
    paths = tuple(e.path for e in tree.paths() if ecosystem(e.path) is not None)
    if len(paths) > 1000:
        raise PackageRejected("manifest_limit", ())
    blobs, refused = tree.read_many(paths, 4 * 1024 * 1024)
    invalid = set(refused) - unchanged
    if strict and invalid:
        raise PackageRejected("manifest_invalid", tuple(sorted(invalid)))
    return dict(blobs)


def result_manifests(tree: SourceTree, revision: str) -> dict[str, bytes]:
    result = SourceTree(tree.repo, revision, object_kind="tree")
    before = {e.path: (e.blob_id, e.kind) for e in tree.paths()}
    unchanged = frozenset(e.path for e in result.paths() if before.get(e.path) == (e.blob_id, e.kind))
    return manifests(result, strict=True, unchanged=unchanged)


def readable_snapshot(
    tree: SourceTree, before: Mapping[str, bytes], after: dict[str, bytes]
) -> dict[str, bytes]:
    missing = {
        e.path: e.blob_id for e in tree.paths() if ecosystem(e.path) is not None and e.path not in before
    }
    return {
        path: blob
        for path, blob in after.items()
        if path not in missing or sha1(f"blob {len(blob)}\0".encode() + blob).hexdigest() != missing[path]
    }


def undeclared_packages(
    before: Mapping[str, bytes],
    after: Mapping[str, bytes],
    known: set[Package],
    declared: set[Package],
) -> tuple[tuple[str, str], ...]:
    allowed = existing_packages(before) | known | declared
    problems = []
    for path in after:
        kind = ecosystem(path)
        if kind is None or before.get(path) == after[path]:
            continue
        try:
            names = manifest_packages(path, after, include_local=False)
        except _ERRORS:
            raise PackageRejected("manifest_invalid", (path,)) from None
        problems.extend((name, path) for name in names if (kind, name) not in allowed)
    return tuple(sorted(problems))


PROMPT_LIMIT = 12000


def prompt_lines(stacks: tuple[LibraryStack, ...], existing: set[Package]) -> tuple[str, ...]:
    lines = ["Library packages (ecosystem:name; supported version, unspecified when absent):"]
    if not stacks:
        lines.append("No pinned Library: only existing packages are free; declare every other package.")
    entries = [
        "Stack " + s.id + ": " + ", ".join(f"{k}={v}" for k, v in sorted(s.supports.items()))
        for s in sorted(stacks, key=lambda s: s.id)
    ]
    entries += [
        f"Known {kind}:{name} {version or 'unspecified'}"
        for (kind, name), version in sorted(package_versions(stacks).items())
    ]
    entries += [f"Existing {kind}:{name}" for kind, name in sorted(existing)]
    used = sum(len(line) + 1 for line in lines)
    for index, entry in enumerate(entries):
        line = mask_secrets(entry.encode()).decode().replace("\r", r"\r").replace("\n", r"\n")[:300]
        if used + len(line) + 80 > PROMPT_LIMIT:
            lines.append(
                f"Package context omitted entries={len(entries) - index}; validation uses the full set."
            )
            break
        lines.append(line)
        used += len(line) + 1
    return tuple(lines)
