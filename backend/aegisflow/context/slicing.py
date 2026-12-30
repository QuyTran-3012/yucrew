"""Chọn file và phụ thuộc trực tiếp của task."""

import ast
import json
import posixpath
import re
from typing import Any

from aegisflow.api.secret_filter import find_secrets
from aegisflow.context.globs import matches
from aegisflow.context.source_tree import SourceTree
from aegisflow.contracts.artifacts import ContextPack
from aegisflow.contracts.base import Contract, FrozenMap


class ContextSlice(Contract):
    paths: tuple[str, ...]
    symbols: FrozenMap[str, tuple[str, ...]]
    size_bytes: int
    new: tuple[str, ...]


def _resolve(target: str, available: set[str]) -> str | None:
    target = posixpath.normpath(target)
    if target == ".." or target.startswith("../") or target.startswith("/"):
        return None
    stem = target[:-3] if target.endswith(".js") else target
    for candidate in (
        target,
        *(stem + ext for ext in (".ts", ".tsx", ".js", ".jsx", ".py")),
        *(target + "/index" + ext for ext in (".ts", ".tsx", ".js", ".jsx")),
        target + "/__init__.py",
    ):
        if candidate in available:
            return candidate
    return None


def _json_with_comments(text: str) -> Any:
    # Chuỗi khớp trước: `"@/*"` và `"**/*.ts"` không phải chú thích.
    string = r'("(?:\\.|[^"\\])*")'
    text = re.sub(string + r"|/\*[\s\S]*?\*/|//[^\n]*", lambda m: m.group(1) or "", text)
    return json.loads(re.sub(string + r"|,(?=\s*[}\]])", lambda m: m.group(1) or "", text))


def _config(directory: str, available: set[str], tree: SourceTree) -> tuple[str, dict[str, Any]]:
    while True:
        config = posixpath.join(directory, "tsconfig.json")
        if config in available:
            blobs, _ = tree.read_many((config,))
            blob = blobs.get(config, b"")
            if not find_secrets(blob):
                try:
                    options = _json_with_comments(blob.decode()).get("compilerOptions", {})
                    base = posixpath.normpath(posixpath.join(directory, options.get("baseUrl", ".")))
                    aliases = options.get("paths", {})
                    return base, aliases if isinstance(aliases, dict) else {}
                except (ValueError, UnicodeDecodeError, AttributeError, TypeError, RecursionError):
                    pass
            break
        if not directory:
            break
        directory = posixpath.dirname(directory)
    return "", {}


def slice_pack(pack: ContextPack, tree: SourceTree, allowed_files: tuple[str, ...]) -> ContextSlice:
    available = set(pack.tree)
    selected = {p for p in available if any(matches(p, pattern) for pattern in allowed_files)}
    new = tuple(sorted(p for p in allowed_files if not any(c in p for c in "*?[") and p not in available))
    blobs, _ = tree.read_many(tuple(sorted(selected)), 512 * 1024)
    configs: dict[str, tuple[str, dict[str, Any]]] = {}
    for path, blob in blobs.items():
        if find_secrets(blob):
            continue
        try:
            text = blob.decode("utf-8")
        except UnicodeDecodeError:
            continue
        targets: list[str] = []
        directory = posixpath.dirname(path)
        if path.endswith(".py"):
            try:
                nodes = ast.walk(ast.parse(text))
                for node in nodes:
                    if isinstance(node, ast.Import):
                        targets.extend(alias.name.replace(".", "/") for alias in node.names)
                    elif isinstance(node, ast.ImportFrom):
                        base = directory if node.level else ""
                        for _ in range(max(0, node.level - 1)):
                            base = posixpath.dirname(base)
                        module = (node.module or "").replace(".", "/")
                        prefix = posixpath.join(base, module)
                        targets.append(prefix)
                        targets.extend(posixpath.join(prefix, a.name) for a in node.names)
            except (SyntaxError, ValueError, RecursionError, MemoryError):
                continue
            roots = ("", "src", path.split("/")[0])
            targets = [posixpath.join(root, target) for target in targets for root in roots]
        else:
            imports = re.findall(
                r"""(?:\bfrom\s*|\bimport\s*\(?\s*|\brequire\s*\(\s*)["']([^"']+)["']""", text
            )
            if directory not in configs:
                configs[directory] = _config(directory, available, tree)
            base, aliases = configs[directory]
            for value in imports:
                if value.startswith("."):
                    targets.append(posixpath.join(directory, value))
                else:
                    for pattern, replacements in aliases.items():
                        if not isinstance(replacements, list):
                            continue
                        left, star, right = pattern.partition("*")
                        if value.startswith(left) and value.endswith(right) and (star or value == pattern):
                            middle = value[len(left) : len(value) - len(right) if right else None]
                            targets.extend(
                                posixpath.join(base, replacement.replace("*", middle))
                                for replacement in replacements
                                if isinstance(replacement, str)
                            )
                    if base:
                        targets.append(posixpath.join(base, value))
        for target in targets:
            resolved = _resolve(target, available)
            if resolved:
                selected.add(resolved)
    paths = tuple(sorted(selected))
    symbols = {path: pack.symbols[path] for path in paths if path in pack.symbols}
    size = sum(entry.size or 0 for entry in tree.paths() if entry.path in selected)
    return ContextSlice(paths=paths, symbols=symbols, size_bytes=size, new=new)
