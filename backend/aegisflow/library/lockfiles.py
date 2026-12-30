"""Đọc manifest và lock Python, Rust từ nội dung đã giới hạn."""

import re
import tomllib
from collections.abc import Callable, Mapping
from pathlib import PurePosixPath
from typing import Any

from aegisflow.api.secret_filter import find_secrets
from aegisflow.context.stack import _python_deps, _requirement


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def parents(folder: str) -> tuple[str, ...]:
    path = PurePosixPath(folder)
    return tuple(str(p) for p in (path, *path.parents))


def read(path: str, blobs: Mapping[str, bytes]) -> str:
    blob = blobs[path]
    if find_secrets(blob):
        raise ValueError
    return blob.decode()


def toml(path: str, blobs: Mapping[str, bytes]) -> dict[str, Any]:
    return tomllib.loads(read(path, blobs))


def declarations(
    filename: str,
    obj: dict[str, Any],
    text: str,
    folder: str,
    blobs: Mapping[str, bytes],
    paths: set[str],
    *,
    normalize: Callable[[str], str] = norm,
) -> dict[str, str]:
    if filename == "requirements.txt":
        result = {}
        for line in text.splitlines():
            line = line.split(" #", 1)[0].strip()
            if line.startswith(("-", ".", "/")) or re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", line):
                continue
            dep = _requirement(line)
            if dep:
                result[normalize(dep[0])] = dep[1]
        return result
    if filename == "pyproject.toml":
        result = {normalize(n): v for n, v, _ in _python_deps(obj)}
        tool = obj.get("tool", {})
        poetry = tool.get("poetry", {}) if isinstance(tool, dict) else {}
        deps = poetry.get("dependencies", {}) if isinstance(poetry, dict) else {}
        if isinstance(deps, dict):
            for name, value in deps.items():
                if isinstance(value, dict) and any(k in value for k in ("git", "path", "url")):
                    result[normalize(name)] = "external_source"
        return result
    result = {}
    workspace: dict[str, Any] = {}
    for parent in parents(folder):
        path = str(PurePosixPath(parent) / "Cargo.toml")
        if path in paths:
            candidate = toml(path, blobs)
            ws = candidate.get("workspace", {})
            if (
                isinstance(ws, dict)
                and isinstance(ws.get("dependencies", {}), dict)
                and "workspace" in candidate
            ):
                workspace = ws.get("dependencies", {})
                break
    for section in ("dependencies", "dev-dependencies", "build-dependencies"):
        values = obj.get(section, {})
        if not isinstance(values, dict):
            raise ValueError
        for name, value in values.items():
            if isinstance(value, dict) and value.get("workspace") is True:
                inherited = workspace.get(name)
                if inherited is None:
                    result[normalize(name)] = "external_source"
                    continue
                value = inherited
            if isinstance(value, dict):
                package = value.get("package", name)
                if not isinstance(package, str):
                    raise ValueError
                source = any(k in value for k in ("git", "path", "url"))
                spec = "external_source" if source else value.get("version", "*")
            else:
                package, spec = name, value
            if not isinstance(spec, str):
                raise ValueError
            result[normalize(package)] = spec
    return result


def lock_version(
    name: str,
    spec: str | None,
    folder: str,
    kind: str,
    blobs: Mapping[str, bytes],
    paths: set[str],
    exact: Any,
    root_name: str | None,
    requirements: bool,
) -> tuple[str | None, str | None]:
    if spec and (
        spec == "external_source" or re.search(r"(?:\s@\s|://|^(?:git\+|git:|file:|\.{1,2}/|/))", spec, re.I)
    ):
        return None, "external_source"
    for parent in parents(folder):
        for filename in ("uv.lock", "poetry.lock") if kind == "python" else ("Cargo.lock",):
            path = str(PurePosixPath(parent) / filename)
            if path not in paths:
                continue
            try:
                obj = toml(path, blobs)
                packages = obj.get("package")
                if not isinstance(packages, list) or any(
                    not isinstance(p, dict) or not isinstance(p.get("name"), str) for p in packages
                ):
                    raise ValueError
                if filename == "uv.lock" and spec is not None:
                    roots = [p for p in packages if root_name and norm(p["name"]) == norm(root_name)]
                    if not roots:
                        return None, "stale_lock"
                    declared = []
                    for root in roots:
                        for key in ("dependencies", "dev-dependencies", "optional-dependencies"):
                            values = root.get(key, [])
                            groups = values.values() if isinstance(values, dict) else (values,)
                            for group in groups:
                                if not isinstance(group, list):
                                    raise ValueError
                                for dep in group:
                                    if not isinstance(dep, dict) or not isinstance(dep.get("name"), str):
                                        raise ValueError
                                    declared.append(norm(dep["name"]))
                    if norm(name) not in declared:
                        return None, "stale_lock"
                matches = [p for p in packages if norm(p["name"]) == norm(name)]
                if not matches:
                    return None, "package_missing"
                for item in matches:
                    source = item.get("source")
                    if isinstance(source, dict) and (
                        any(k in source for k in ("git", "path", "url", "directory"))
                        or source.get("type") in ("git", "directory", "file", "url")
                    ):
                        return None, "external_source"
                    if isinstance(source, str) and not source.startswith("registry+"):
                        return None, "external_source"
                    if source is not None and not isinstance(source, (str, dict)):
                        raise ValueError
                versions = {exact(p.get("version")) for p in matches}
                if None in versions:
                    return None, "invalid_version"
                if len(versions) != 1:
                    return None, "ambiguous_version"
                return next(iter(versions)), None
            except (KeyError, ValueError, UnicodeError, TypeError, RecursionError):
                return None, "unreadable_lock"
    if requirements and spec and spec.startswith("=="):
        version = exact(spec[2:].strip())
        if version:
            return version, None
    return None, "no_lock"


def tool_version(
    folder: str, kind: str, obj: dict[str, Any], blobs: Mapping[str, bytes], paths: set[str], exact: Any
) -> tuple[str | None, str]:
    if kind == "python":
        project = obj.get("project", {})
        value = project.get("requires-python") if isinstance(project, dict) else None
        if isinstance(value, str) and value.startswith("==") and (version := exact(value[2:].strip())):
            return version, ""
        names = (".python-version",)
    else:
        names = ("rust-toolchain.toml", "rust-toolchain")
    for parent in parents(folder):
        for name in names:
            path = str(PurePosixPath(parent) / name)
            if path in paths:
                try:
                    value = (
                        toml(path, blobs).get("toolchain", {}).get("channel")
                        if name.endswith(".toml")
                        else read(path, blobs).strip()
                    )
                    return exact(value), f"{kind}_version_unknown"
                except (KeyError, ValueError, UnicodeError, TypeError, AttributeError, RecursionError):
                    return None, f"{kind}_version_unknown"
    return None, f"{kind}_version_unknown"
