"""Xem trước cây template, không ghi dữ liệu."""

import re
from typing import Literal

from aegisflow.bootstrap.contracts import Boundary, Template
from aegisflow.bootstrap.templates import import_targets, render_tree
from aegisflow.contracts.base import Contract, FrozenMap


class FileView(Contract):
    path: str
    size: int
    sha256: str
    content: str | None
    reason: str | None


class Edge(Contract):
    source: str
    target: str


class Diagram(Contract):
    nodes: tuple[str, ...]
    edges: tuple[Edge, ...]
    forbidden: tuple[Boundary, ...]


class Permission(Contract):
    value: str
    reason: str


class CommandPermission(Contract):
    name: str
    argv: tuple[str, ...]
    reason: str


class Permissions(Contract):
    hosts: tuple[Permission, ...]
    commands: tuple[CommandPermission, ...]
    rules: tuple[Permission, ...]
    skills: tuple[Permission, ...]
    github: tuple[Permission, ...]


class Task(Contract):
    key: str
    title: str
    allowedFiles: tuple[str, ...]
    dependencies: tuple[str, ...]
    checks: tuple[str, ...]


class Preview(Contract):
    digest: str
    template: str
    version: str
    options: FrozenMap[str, object]
    files: tuple[FileView, ...]
    diagram: Diagram
    permissions: Permissions
    creation: Literal["off", "available"]
    plan: tuple[Task, ...]


def _node(path: str) -> str | None:
    parts = path.split("/")
    if len(parts) < 3 or parts[0] != "src":
        return None
    if parts[1] in {"features", "adapters", "domains"} and len(parts) >= 4:
        return "/".join(parts[:3])
    return "/".join(parts[:2])


def preview(template: Template, options: dict, capability: Literal["off", "on"]) -> Preview:
    tree = render_tree(template, options)
    nodes = tuple(sorted({node for f in tree.files if (node := _node(f.path))}))
    edges = set()
    for file in tree.files:
        source = _node(file.path)
        for target_path in import_targets(file):
            target = next(
                (node for node in nodes if target_path == node or target_path.startswith(node + "/")), None
            )
            if source and target and source != target:
                edges.add((source, target))
    groups: dict[str, list[str]] = {"base": []}
    for file in tree.files:
        node = _node(file.path)
        group = (
            node if node and (node.startswith("src/adapters/") or node.startswith("src/domains/")) else "base"
        )
        groups.setdefault(group, []).append(file.path)
    checks = tuple(template.commands)
    plan = tuple(
        Task(
            key=key,
            title="Project base" if key == "base" else key,
            allowedFiles=tuple(paths),
            dependencies=() if key == "base" else ("base",),
            checks=checks,
        )
        for key, paths in groups.items()
    )
    permissions = Permissions(
        hosts=tuple(Permission(value=v, reason="package_registry") for v in tree.hosts),
        commands=tuple(
            CommandPermission(name=k, argv=v, reason="scaffold_check") for k, v in tree.commands.items()
        ),
        rules=tuple(Permission(value=v, reason="template_rule") for v in tree.rules),
        skills=tuple(Permission(value=v, reason="template_skill") for v in tree.skills),
        github=tuple(
            Permission(value=v, reason="repository_creation")
            for v in ("contents", "pull_requests", "administration")
        ),
    )
    return Preview(
        digest=tree.digest,
        template=template.id,
        version=template.version,
        options=options,
        files=tuple(
            FileView(
                path=f.path,
                size=f.size,
                sha256=f.sha256,
                content=None if f.path == template.lockfile or f.size > 65536 else f.content,
                reason="lockfile" if f.path == template.lockfile else "too_large" if f.size > 65536 else None,
            )
            for f in tree.files
        ),
        diagram=Diagram(
            nodes=nodes,
            edges=tuple(Edge(source=s, target=t) for s, t in sorted(edges)),
            forbidden=template.boundaries,
        ),
        permissions=permissions,
        creation="available" if capability == "on" else "off",
        plan=plan,
    )


class Diff(Contract):
    added: tuple[str, ...]
    removed: tuple[str, ...]
    changed: tuple[str, ...]
    commands: tuple[str, ...]
    hosts: tuple[str, ...]
    rules: tuple[str, ...]
    skills: tuple[str, ...]


def compare(left: Preview, right: Preview) -> Diff:
    a = {f.path: f.sha256 for f in left.files}
    b = {f.path: f.sha256 for f in right.files}

    def differences(x: tuple, y: tuple) -> tuple[str, ...]:
        return tuple(sorted(set(x) ^ set(y)))

    def command_values(p: Preview) -> tuple[str, ...]:
        return tuple(f"{c.name}: {re.sub(r'\\s+', ' ', ' '.join(c.argv))}" for c in p.permissions.commands)

    return Diff(
        added=tuple(sorted(b.keys() - a.keys())),
        removed=tuple(sorted(a.keys() - b.keys())),
        changed=tuple(sorted(k for k in a.keys() & b.keys() if a[k] != b[k])),
        commands=differences(command_values(left), command_values(right)),
        hosts=differences(
            tuple(p.value for p in left.permissions.hosts), tuple(p.value for p in right.permissions.hosts)
        ),
        rules=differences(
            tuple(p.value for p in left.permissions.rules), tuple(p.value for p in right.permissions.rules)
        ),
        skills=differences(
            tuple(p.value for p in left.permissions.skills), tuple(p.value for p in right.permissions.skills)
        ),
    )
