"""Nhận diện công nghệ từ khai báo trong commit."""

import json
import re
import tomllib
from pathlib import PurePosixPath
from typing import Any

from aegisflow.api.secret_filter import find_secrets
from aegisflow.context.globs import overlaps
from aegisflow.context.source_tree import SourceTree
from aegisflow.contracts.artifacts import Framework, Stack, StackSignal

_PACKAGES = {
    "@nestjs/core": ("framework", "nestjs"),
    "vue": ("framework", "vue"),
    **{name: ("db", "mongodb") for name in ("mongodb", "mongoose", "pymongo", "motor")},
    **{name: ("db", "redis") for name in ("redis", "ioredis")},
    **{
        name: ("db", "mysql")
        for name in ("mysql2", "mysql", "pymysql", "mysqlclient", "aiomysql", "mysql-connector-python")
    },
    "sqlx": ("db", "sqlx"),
    "next": ("framework", "next"),
    "react": ("framework", "react"),
    "zod": ("framework", "zod"),
    "fastapi": ("framework", "fastapi"),
    "django": ("framework", "django"),
    "typescript": ("lang", "typescript"),
    "vitest": ("test", "vitest"),
    "@playwright/test": ("test", "playwright"),
    "playwright": ("test", "playwright"),
    "pytest": ("test", "pytest"),
    "psycopg": ("db", "postgres"),
    "psycopg2": ("db", "postgres"),
    "asyncpg": ("db", "postgres"),
    "pg": ("db", "postgres"),
    "sqlalchemy": ("db", "sqlalchemy"),
    "prisma": ("db", "prisma"),
    "@prisma/client": ("db", "prisma"),
    "tailwindcss": ("ui", "tailwind"),
}
_VERSIONED_PACKAGES = frozenset(
    {
        "@nestjs/core",
        "vue",
        "mongodb",
        "mongoose",
        "pymongo",
        "motor",
        "redis",
        "ioredis",
        "mysql2",
        "mysql",
        "pymysql",
        "mysqlclient",
        "aiomysql",
        "mysql-connector-python",
        "sqlx",
    }
)
_LOCKS = {
    "package-lock.json": "npm",
    "pnpm-lock.yaml": "pnpm",
    "yarn.lock": "yarn",
    "uv.lock": "uv",
    "poetry.lock": "poetry",
}


def declared_packages(stack: Stack) -> frozenset[str]:
    return frozenset(
        match.group(1)
        for signal in stack.signals
        if (match := re.fullmatch(r"line [0-9]+: (.+)", signal.evidence)) and match.group(1) in _PACKAGES
    )


def _mapping(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError
    return value


def _list(value: Any) -> list[Any]:
    if not isinstance(value, list):
        raise ValueError
    return value


def _known(name: str) -> str | None:
    key = name.lower().replace("_", "-")
    return key if key in _PACKAGES else None


def _version(value: str) -> str:
    value = value.strip()
    if re.search(r"://|^(?:git\+|git:|git@|github:|file:|link:|workspace:|/|\.{1,2}/)|\s@\s", value, re.I):
        return "url"
    if value == "*" or re.fullmatch(r"[vV]?\d[\w.+-]*|[\d*^~<>=!.,| +\-]+", value):
        return value
    return "unknown"


def _requirement(value: str) -> tuple[str, str] | None:
    match = re.match(r"^\s*([A-Za-z0-9][\w.-]*)(?:\[[^\]]*\])?\s*(.*)$", value)
    if not match:
        return None
    rest = match.group(2).split(";", 1)[0].strip()
    return match.group(1), rest or "*"


def _json_keys(text: str, start: int) -> dict[str, tuple[int, int]]:
    decoder = json.JSONDecoder()
    result: dict[str, tuple[int, int]] = {}
    pos = start + 1
    while True:
        while text[pos] in " \t\r\n,":
            pos += 1
        if text[pos] == "}":
            return result
        key, end = decoder.raw_decode(text, pos)
        value_start = end
        while text[value_start] in " \t\r\n:":
            value_start += 1
        _, value_end = decoder.raw_decode(text, value_start)
        result[key] = (pos, value_start)
        pos = value_end


def _json_line(text: str, section: str, dep: str) -> int:
    try:
        start = len(text) - len(text.lstrip())
        section_position = _json_keys(text, start)[section][1]
        position = _json_keys(text, section_position)[dep][0]
        return text.count("\n", 0, position) + 1
    except (ValueError, KeyError, IndexError, RecursionError, AttributeError):
        return 1


def _toml_line(text: str, dep: str, section: str) -> int:
    current = ""
    pattern = re.compile(r"(?<![\w.-])" + re.escape(dep) + r"(?=\.workspace\s*=|[^\w.-]|$)", re.I)
    for number, line in enumerate(text.splitlines(), 1):
        header = re.match(r"^\s*\[([^]]+)\]", line)
        if header:
            current = header.group(1)
        elif current == section and pattern.search(line.split("#", 1)[0]):
            return number
    return 1


def _cargo_line(text: str, dep: str, section: str) -> int:
    def normalise(value: str) -> str:
        return value.replace('"', "").replace("'", "")

    section = normalise(section)
    current = ""
    for number, line in enumerate(text.splitlines(), 1):
        header = re.match(r"^\s*\[([^]]+)\]", line)
        if header:
            current = normalise(header.group(1))
            if current == f"{section}.{dep}":
                return number
        elif current == section and re.match(
            r"^\s*[\"']?" + re.escape(dep) + r"[\"']?(?:\.workspace)?\s*=", line
        ):
            return number
    return 1


def _python_deps(obj: dict[str, Any]) -> list[tuple[str, str, str]]:
    result: list[tuple[str, str, str]] = []
    project = _mapping(obj.get("project", {}))

    def add_list(values: Any, section: str) -> None:
        for value in _list(values):
            if not isinstance(value, str):
                raise ValueError
            dep = _requirement(value)
            if dep:
                result.append((*dep, section))

    add_list(project.get("dependencies", []), "project")
    for values in _mapping(project.get("optional-dependencies", {})).values():
        add_list(values, "project.optional-dependencies")
    for values in _mapping(obj.get("dependency-groups", {})).values():
        add_list(values, "dependency-groups")
    tool = _mapping(obj.get("tool", {}))
    uv = _mapping(tool.get("uv", {}))
    add_list(uv.get("dev-dependencies", []), "tool.uv")
    poetry = _mapping(tool.get("poetry", {}))
    sections = [("tool.poetry.dependencies", poetry.get("dependencies", {}))]
    for name, group in _mapping(poetry.get("group", {})).items():
        sections.append((f"tool.poetry.group.{name}.dependencies", _mapping(group).get("dependencies", {})))
    for section, values in sections:
        for name, value in _mapping(values).items():
            if isinstance(value, dict):
                value = value.get("version", "*")
            if not isinstance(value, str):
                raise ValueError
            result.append((name, value, section))
    return result


def _lock_versions(name: str, text: str) -> dict[str, str]:
    result: dict[str, str] = {}
    if name == "package-lock.json":
        packages = _mapping(_mapping(json.loads(text)).get("packages", {}))
        for key, value in packages.items():
            value = _mapping(value)
            dep = key.removeprefix("node_modules/")
            if (
                key.startswith("node_modules/")
                and "node_modules/" not in dep
                and isinstance(value.get("version"), str)
            ):
                result[dep.lower()] = value["version"]
    elif name == "uv.lock":
        for value in _list(tomllib.loads(text).get("package", [])):
            item = _mapping(value)
            if isinstance(item.get("name"), str) and isinstance(item.get("version"), str):
                result[item["name"].lower()] = item["version"]
    return result


def _nearest(path: str, locks: dict[str, dict[str, str]], lockname: str) -> dict[str, str]:
    directory = PurePosixPath(path).parent
    for parent in (directory, *directory.parents):
        key = str(parent / lockname)
        if key in locks:
            return locks[key]
    return {}


def _candidates(tree: SourceTree) -> tuple[tuple[str, ...], tuple[str, ...], int]:
    manifests, css = [], []
    for entry in sorted(tree.paths(), key=lambda e: e.path):
        path = entry.path
        if "node_modules" in path.split("/"):
            continue
        name = PurePosixPath(path).name
        if name.endswith(".css"):
            css.append(path)
        elif (
            name
            in {
                *_LOCKS,
                "package.json",
                "Cargo.toml",
                "pyproject.toml",
                "components.json",
                "alembic.ini",
                "Dockerfile",
                "tsconfig.json",
            }
            or re.fullmatch(r"requirements[^/]*\.txt", name)
            or re.match(r"(tailwind|playwright|vitest|next)\.config\.", name)
            or path.endswith("prisma/schema.prisma")
        ):
            manifests.append(path)
    return tuple(manifests[:200]), tuple(css[:200]), max(0, len(manifests) - 200) + max(0, len(css) - 200)


def _declarations(name: str, text: str) -> list[tuple[str, str, int]]:
    deps: list[tuple[str, str, int]] = []
    if name == "package.json":
        obj = _mapping(json.loads(text))
        for section in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies"):
            for key, value in _mapping(obj.get(section, {})).items():
                if not isinstance(value, str):
                    raise ValueError
                if _known(key):  # tìm dòng phải quét lại file, chỉ làm cho gói cần đến
                    deps.append((key, value, _json_line(text, section, key)))
    elif name == "pyproject.toml":
        for key, value, section in _python_deps(tomllib.loads(text)):
            if _known(key):
                deps.append((key, value, _toml_line(text, key, section)))
    elif re.fullmatch(r"requirements[^/]*\.txt", name):
        for line, value in enumerate(text.splitlines(), 1):
            dep = _requirement(value)
            if dep:
                deps.append((*dep, line))
    return deps


def _marker(path: str, text: str) -> tuple[str, str, int] | None:
    name = PurePosixPath(path).name
    if name == "components.json":  # tsconfig.json được phép có chú thích nên chỉ xét sự có mặt
        _mapping(json.loads(text))
    for prefix, group, label in (
        ("tailwind.config.", "ui", "tailwind"),
        ("vitest.config.", "test", "vitest"),
        ("playwright.config.", "test", "playwright"),
        ("next.config.", "framework", "next"),
    ):
        if name.startswith(prefix):
            return group, label, 1
    markers = {
        "components.json": ("ui", "shadcn"),
        "alembic.ini": ("db", "alembic"),
        "tsconfig.json": ("lang", "typescript"),
        "Dockerfile": ("signal", "docker"),
    }
    if name in markers:
        return (*markers[name], 1)
    if path.endswith("prisma/schema.prisma"):
        return "db", "prisma", 1
    if name.endswith(".css"):
        for line, value in enumerate(text.splitlines(), 1):
            if "@theme" in value:
                return "ui", "tailwind", line
    return None


def _collect_locks(
    manifests: tuple[str, ...], blobs: dict[str, bytes], rejected: dict[str, str]
) -> dict[str, dict[str, str]]:
    locks: dict[str, dict[str, str]] = {}
    for path in manifests:
        name = PurePosixPath(path).name
        if name in _LOCKS and path in blobs and not find_secrets(blobs[path]):
            try:
                locks[path] = _lock_versions(name, blobs[path].decode("utf-8"))
            except (ValueError, UnicodeDecodeError, TypeError, RecursionError):
                rejected[path] = "parse_error"
    return locks


def _scope_paths(tree: SourceTree, manifests: tuple[str, ...], files: tuple[str, ...]) -> set[str]:
    roots = {
        str(PurePosixPath(path).parent)
        for path in manifests
        if PurePosixPath(path).name in {"package.json", "pyproject.toml", "Cargo.toml"}
        or re.fullmatch(r"requirements[^/]*\.txt", PurePosixPath(path).name)
    }
    selected: set[str] = set()
    # Include existing matching paths and the static prefix for new files/globs.
    candidates = [
        entry.path for entry in tree.paths() if any(overlaps(entry.path, pattern) for pattern in files)
    ]
    candidates += [
        prefix for pattern in files if (prefix := re.split(r"[*?\[]", pattern, maxsplit=1)[0].rstrip("/"))
    ]
    for path in candidates:
        directory = PurePosixPath(path).parent
        if path in roots:
            directory = PurePosixPath(path)
        for parent in (directory, *directory.parents):
            if str(parent) in roots:
                selected.add(str(parent))
                break
    return selected


def detect_stack(tree: SourceTree, files: tuple[str, ...] | None = None) -> Stack:
    manifests, css, omitted = _candidates(tree)
    blobs, rejected = tree.read_many(manifests, 4 * 1024 * 1024)
    css_blobs, css_rejected = tree.read_many(css, 256 * 1024)
    blobs = dict(blobs) | dict(css_blobs)
    rejected = dict(rejected) | dict(css_rejected)
    signals: list[StackSignal] = []
    groups: dict[str, set[str]] = {key: set() for key in ("lang", "ui", "db", "test")}
    frameworks: dict[str, tuple[tuple[int, str], str]] = {}
    locks = _collect_locks(manifests, blobs, rejected)
    # File không thuộc thư mục nào có manifest thì nhìn cả repo.
    folders = (_scope_paths(tree, manifests, files) or None) if files else None
    for path in (*manifests, *css):
        name = PurePosixPath(path).name
        if folders is not None and str(PurePosixPath(path).parent) not in folders:
            continue
        if path in rejected or find_secrets(blobs[path]):
            signals.append(StackSignal(source=path, evidence=f"unreadable: {rejected.get(path, 'secret')}"))
            continue
        previous_groups = {key: value.copy() for key, value in groups.items()}
        previous_frameworks = frameworks.copy()
        signal_count = len(signals)
        try:
            text = blobs[path].decode("utf-8")
            deps = _declarations(name, text)
            marker = _marker(path, text)
            if name == "Cargo.toml":
                cargo = _mapping(tomllib.loads(text))
                package = _mapping(cargo.get("package", {}))
                workspace: dict[str, Any] = {}
                for parent in PurePosixPath(path).parent.parents:
                    root_path = str(parent / "Cargo.toml")
                    if (
                        root_path in blobs
                        and root_path not in rejected
                        and not find_secrets(blobs[root_path])
                    ):
                        try:
                            root = tomllib.loads(blobs[root_path].decode("utf-8"))
                            candidate = _mapping(root.get("workspace", {}))
                            relative = str(PurePosixPath(path).parent.relative_to(parent))
                            if any(
                                overlaps(relative, member)
                                for member in _list(candidate.get("members", []))
                                if isinstance(member, str)
                            ):
                                workspace = candidate
                                break
                        except (ValueError, UnicodeDecodeError, TypeError):
                            continue
                groups["lang"].add("rust")
                signals.append(StackSignal(source=path, evidence="line 1: rust"))
                for field in ("edition", "rust-version"):
                    value = package.get(field)
                    if isinstance(value, dict) and value.get("workspace") is True:
                        value = _mapping(workspace.get("package", {})).get(field)
                    if isinstance(value, str):
                        signals.append(
                            StackSignal(
                                source=path,
                                evidence=(
                                    f"line {_toml_line(text, field, 'package')}: {field}={_version(value)}"
                                ),
                            )
                        )
                sections = [
                    (section, cargo.get(section, {}))
                    for section in ("dependencies", "dev-dependencies", "build-dependencies")
                ]
                for target, values in _mapping(cargo.get("target", {})).items():
                    for section in ("dependencies", "dev-dependencies", "build-dependencies"):
                        sections.append((f"target.{target}.{section}", _mapping(values).get(section, {})))
                for section, values in sections:
                    for key, value in _mapping(values).items():
                        item = _mapping(value) if isinstance(value, dict) else {"version": value}
                        if item.get("workspace") is True:
                            inherited = _mapping(workspace.get("dependencies", {})).get(key)
                            if inherited is None:
                                continue
                            inherited = (
                                _mapping(inherited) if isinstance(inherited, dict) else {"version": inherited}
                            )
                            features = _list(inherited.get("features", [])) + _list(item.get("features", []))
                            item = inherited | {k: v for k, v in item.items() if k != "workspace"}
                            if features:
                                item["features"] = features
                        actual = item.get("package", key)
                        version = item.get("version", "*")
                        if not isinstance(actual, str) or not isinstance(version, str):
                            raise ValueError
                        line = _cargo_line(text, key, section)
                        deps.append((actual, version, line))
                        if actual == "sqlx":
                            for feature in _list(item.get("features", [])):
                                if feature in ("postgres", "mysql", "sqlite"):
                                    groups["db"].add("postgres" if feature == "postgres" else feature)
                                    signals.append(
                                        StackSignal(source=path, evidence=f"line {line}: sqlx-{feature}")
                                    )
            if name in _LOCKS:
                signals.append(StackSignal(source=path, evidence=f"line 1: {_LOCKS[name]}"))
            if name == "pyproject.toml" or re.fullmatch(r"requirements[^/]*\.txt", name):
                groups["lang"].add("python")
                signals.append(StackSignal(source=path, evidence="line 1: python"))
            for dep, version, line in deps:
                key = _known(dep)
                if key is None:
                    continue
                group, label = _PACKAGES[key]
                signals.append(StackSignal(source=path, evidence=f"line {line}: {key}"))
                if key in _VERSIONED_PACKAGES:
                    signals.append(
                        StackSignal(source=path, evidence=f"line {line}: {key}={_version(version)}")
                    )
                if group == "framework":
                    lock = _nearest(path, locks, "package-lock.json" if name == "package.json" else "uv.lock")
                    rank = (len(path), path)
                    if label not in frameworks or rank < frameworks[label][0]:
                        frameworks[label] = (
                            rank,
                            _version(version if key in _VERSIONED_PACKAGES else lock.get(key, version)),
                        )
                else:
                    groups[group].add(label)
            if marker:
                group, label, line = marker
                signals.append(StackSignal(source=path, evidence=f"line {line}: {label}"))
                if group == "framework":
                    frameworks.setdefault(label, ((10**9, path), "unknown"))
                elif group != "signal":
                    groups[group].add(label)
        except (ValueError, UnicodeDecodeError, TypeError, RecursionError):
            groups = previous_groups
            frameworks = previous_frameworks
            del signals[signal_count:]
            signals.append(StackSignal(source=path, evidence="unreadable: parse_error"))
    omitted += max(0, len(signals) - 299) if omitted or len(signals) > 300 else 0
    if omitted:
        source = (manifests or css)[0]
        signals = signals[:299] + [StackSignal(source=source, evidence=f"omitted: {omitted}")]
    return Stack(
        lang=tuple(sorted(groups["lang"])),
        framework=tuple(Framework(name=k, version=v[1]) for k, v in sorted(frameworks.items())),
        ui=tuple(sorted(groups["ui"])),
        db=tuple(sorted(groups["db"])),
        test=tuple(sorted(groups["test"])),
        signals=tuple(signals),
    )
