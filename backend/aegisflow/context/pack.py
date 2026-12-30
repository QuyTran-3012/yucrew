"""Dựng chỉ mục tĩnh cho một commit."""

import hashlib
import json
import re
import shlex
import tomllib
from collections import Counter
from pathlib import PurePosixPath
from typing import Literal

from aegisflow.api.secret_filter import find_secrets
from aegisflow.context.slicing import ContextSlice, slice_pack  # noqa: F401
from aegisflow.context.source_tree import SourceTree, is_protected
from aegisflow.context.sources import NESTED_INSTRUCTION_NAMES, ROOT_INSTRUCTION_NAMES
from aegisflow.context.stack import detect_stack
from aegisflow.context.symbols import extract_symbols
from aegisflow.contracts.artifacts import Component, ContextPack, DesignSystem, RuleSource
from aegisflow.contracts.base import canonical_json

EXTRACTOR_VERSION = "1"


def _indexable(path: str) -> bool:
    parts = path.split("/")
    return (
        not ({"node_modules", "dist", "build", ".next"} & set(parts))
        and ".min." not in path
        and PurePosixPath(path).name
        not in {"package-lock.json", "pnpm-lock.yaml", "yarn.lock", "uv.lock", "poetry.lock"}
    )


def _upwards(directory: PurePosixPath) -> tuple[PurePosixPath, ...]:
    return (directory, *directory.parents)


def _package_manager(directory: PurePosixPath, paths: set[str]) -> str:
    # Workspace đặt lockfile ở thư mục cha; file gần nhất thắng.
    for parent in _upwards(directory):
        for lock, manager in (
            ("pnpm-lock.yaml", "pnpm"),
            ("yarn.lock", "yarn"),
            ("package-lock.json", "npm"),
        ):
            if str(parent / lock) in paths:
                return manager
    return "npm"


def build_pack(tree: SourceTree, config_digest: str) -> ContextPack:
    entries = sorted(
        (e for e in tree.paths() if e.kind == "file" and not is_protected(e.path)), key=lambda e: e.path
    )
    selected = entries[:5000]
    paths = tuple(e.path for e in selected)
    candidates = tuple(
        e.path for e in selected if _indexable(e.path) and e.size is not None and e.size <= 512 * 1024
    )
    blobs, _ = tree.read_many(candidates, 512 * 1024)
    texts: dict[str, str] = {}
    for path, blob in blobs.items():
        if not find_secrets(blob):
            try:
                texts[path] = blob.decode("utf-8")
            except UnicodeDecodeError:
                pass
    symbols = {path: names for path, text in texts.items() if (names := extract_symbols(path, text))}
    commands: dict[Literal["test", "lint", "typecheck", "build", "dev"], str] = {}
    locks = set(paths)
    manifests = sorted(
        (p for p in texts if PurePosixPath(p).name in {"package.json", "pyproject.toml"}),
        key=lambda p: (len(p), p),
    )
    for path in manifests:
        directory = str(PurePosixPath(path).parent)
        prefix = "" if directory == "." else f"cd {shlex.quote(directory)} && "
        if path.endswith("package.json"):
            try:
                obj = json.loads(texts[path])
                scripts = obj.get("scripts", {})
                if not isinstance(scripts, dict):
                    continue
            except (ValueError, AttributeError):
                continue
            manager = _package_manager(PurePosixPath(directory), locks)
            for key in ("test", "lint", "typecheck", "build", "dev"):
                if key in scripts and key not in commands:
                    commands[key] = f"{prefix}{manager} run {key}"
        else:
            try:
                obj = tomllib.loads(texts[path])
                tools = obj.get("tool", {})
                dependencies = obj.get("project", {}).get("dependencies", [])
                uv = any(str(d / "uv.lock") in locks for d in _upwards(PurePosixPath(directory)))
                runner = "uv run " if uv else ""
                values: dict[Literal["test", "lint", "typecheck"], str | None] = {
                    "test": "pytest"
                    if "pytest" in tools
                    or any(
                        re.match(r"^pytest(?:[\s\[<>=!~;]|$)", d) for d in dependencies if isinstance(d, str)
                    )
                    else None,
                    "lint": "ruff check ." if "ruff" in tools else None,
                    "typecheck": "pyright" if "pyright" in tools else "mypy ." if "mypy" in tools else None,
                }
                for key, value in values.items():
                    if value and key not in commands:
                        commands[key] = prefix + runner + value
            except (ValueError, AttributeError, TypeError):
                continue
    rules = tuple(
        RuleSource(path=path, sha256=hashlib.sha256(blobs[path]).hexdigest())
        for path in texts
        if (
            path in ROOT_INSTRUCTION_NAMES
            or ("/" in path and path.rsplit("/", 1)[1] in NESTED_INSTRUCTION_NAMES)
        )
    )
    tokens: dict[str, str] = {}
    token_sources: list[str] = []
    components: list[Component] = []
    for path, text in texts.items():
        if path.endswith(".css"):
            found = False
            for block in re.findall(r"(?:\:root|@theme(?:\s+\w+)?)\s*\{([^{}]*)\}", text):
                for name, value in re.findall(r"--([\w-]+)\s*:\s*([^;{}]+)", block):
                    if value.strip() and (name in tokens or len(tokens) < 500):
                        tokens[name] = value.strip()
                        found = True
            if found:
                token_sources.append(path)
        if "components" in path.split("/")[:-1] and path.endswith((".tsx", ".jsx")):
            for name in symbols.get(path, ()):
                if len(components) < 500:
                    components.append(Component(name=name, path=path))
    stack = detect_stack(tree)
    preview = (
        "storybook"
        if any(".storybook" in p.split("/")[:-1] for p in paths)
        else "route"
        if any(f.name.lower() == "next" for f in stack.framework)
        else "static_html"
    )
    sizes: Counter[str] = Counter()
    for entry in entries:
        sizes[entry.path.split("/")[0] if "/" in entry.path else "."] += entry.size or 0
    summary = (
        "Repository: "
        + str(len(entries))
        + " files; omitted: "
        + str(len(entries) - len(selected))
        + "; bytes: "
        + ", ".join(f"{key}={value}" for key, value in sorted(sizes.items()))
    )[:2000]
    pack = ContextPack(
        base_sha=tree.sha,
        summary=summary,
        tree=paths,
        symbols=symbols,
        commands=commands,
        rule_sources=rules,
        size_bytes=0,
        config_digest=config_digest,
        extractor_version=EXTRACTOR_VERSION,
        design_system=DesignSystem(
            token_sources=tuple(token_sources),
            tokens=tokens,
            components=tuple(components),
            preview_mode=preview,
        ),
        stack=stack,
    )
    return pack.model_copy(
        update={"size_bytes": len(canonical_json(pack.model_dump(mode="json", exclude={"size_bytes"})))}
    )
