"""Nhận diện candidate từ các byte đã được giới hạn."""

import hashlib
import json
import re
from html.parser import HTMLParser
from pathlib import PurePosixPath
from typing import Literal
from urllib.parse import quote

import yaml
from pydantic import Field

from aegisflow.contracts.base import Contract
from aegisflow.skills_import.unpack import SourceFile


class Repository(Contract):
    owner: str
    repo: str
    commit: str
    stars: int | None = None
    license: str | None = None
    updated_at: str | None = None
    official: bool = False


class Source(Contract):
    url: str
    owner: str
    repo: str
    path: str
    commit: str
    official: bool


class Candidate(Contract):
    id: str
    kind: Literal["skill", "plugin", "mcp"]
    name: str
    summary: str
    source: Source
    stars: int | None
    license: str | None
    updated_at: str | None = Field(serialization_alias="updatedAt")
    bytes: int
    recommended: bool = False


class Part(Contract):
    kind: Literal["skill", "hook", "command", "mcp"]
    name: str
    used: bool


class Found(Contract):
    candidate: Candidate
    files: tuple[SourceFile, ...]
    parts: tuple[Part, ...] = ()


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.chunks: list[str] = []

    def handle_data(self, data: str) -> None:
        self.chunks.append(data)


def _plain(value: object) -> str:
    if not isinstance(value, str):
        return ""
    parser = _Text()
    parser.feed(value)
    text = " ".join(parser.chunks)
    text = re.sub(r"!?\[([^]]+)\]\([^)]*\)", r"\1", text)
    return " ".join(re.sub(r"[`*_#~]", "", text).split())[:1000]


def _json(data: bytes) -> dict[str, object]:
    try:
        result = json.loads(data)
        return result if isinstance(result, dict) else {}
    except (ValueError, UnicodeError, RecursionError):
        return {}


def _front(data: bytes) -> dict[str, object]:
    try:
        text = data.decode("utf-8")
        match = re.match(r"\A\ufeff?---\s*\n(.*?)\n---(?:\s*\n|\s*$)", text, re.S)
        result = yaml.safe_load(match.group(1)) if match else None
        return result if isinstance(result, dict) else {}
    except (ValueError, UnicodeError, yaml.YAMLError, RecursionError):
        return {}


def _folder(path: str) -> str:
    parent = str(PurePosixPath(path).parent)
    return "" if parent == "." else parent


def _within(path: str, folder: str) -> bool:
    return not folder or path.startswith(folder + "/")


def candidates(
    files: tuple[SourceFile, ...],
    repository: Repository,
    *,
    preferred_path: str = "",
    preferred_names: tuple[str, ...] = (),
) -> tuple[Found, ...]:
    by_path = {file.path: file for file in files}
    plugins = sorted(
        _folder(_folder(p))
        for p in by_path
        if p.endswith(".claude-plugin/plugin.json")
        and (p == ".claude-plugin/plugin.json" or p.endswith("/.claude-plugin/plugin.json"))
    )
    skills = sorted(_folder(p) for p in by_path if p == "SKILL.md" or p.endswith("/SKILL.md"))
    mcps: set[str] = set()
    for path, file in by_path.items():
        name = PurePosixPath(path).name
        if name in ("mcp.json", "server.json"):
            mcps.add(_folder(path))
        elif name == "package.json":
            package = _json(file.data)
            dependencies = package.get("dependencies")
            if isinstance(dependencies, dict) and "@modelcontextprotocol/sdk" in dependencies:
                mcps.add(_folder(path))
    entries: list[tuple[Literal["skill", "plugin", "mcp"], str]] = [("plugin", p) for p in plugins]
    for p in skills:
        if not any(_within(p + "/SKILL.md", plugin) for plugin in plugins):
            entries.append(("skill", p))
    for p in sorted(mcps):
        if not any(_within(p + "/x", plugin) for plugin in plugins):
            entries.append(("mcp", p))
    entries.sort(
        key=lambda item: (
            next(
                (i for i, name in enumerate(preferred_names) if name in item[1].split("/")),
                len(preferred_names),
            ),
            not bool(
                preferred_path and (item[1] == preferred_path or item[1].startswith(preferred_path + "/"))
            ),
            item[1],
            item[0],
        )
    )
    result: list[Found] = []
    for kind, folder in entries[:10]:
        selected = tuple(sorted((f for f in files if _within(f.path, folder)), key=lambda f: f.path))
        prefix = folder + "/" if folder else ""
        meta: dict[str, object] = {}
        if kind == "skill":
            meta = _front(by_path[prefix + "SKILL.md"].data)
        elif kind == "plugin":
            meta = _json(by_path[prefix + ".claude-plugin/plugin.json"].data)
        elif prefix + "package.json" in by_path:
            meta = _json(by_path[prefix + "package.json"].data)
        name = _plain(meta.get("name")) or _plain(folder.rsplit("/", 1)[-1] if folder else repository.repo)
        parts: list[Part] = []
        if kind == "plugin":
            parts += [
                Part(kind="skill", name=s.rsplit("/", 1)[-1], used=True)
                for s in skills
                if _within(s + "/SKILL.md", folder)
            ]
            for file in selected:
                relative = file.path[len(prefix) :]
                if relative.startswith("hooks/") and relative.endswith(".json"):
                    parts.append(Part(kind="hook", name=PurePosixPath(relative).stem, used=False))
                if relative.startswith("commands/") and relative.endswith(".md"):
                    parts.append(Part(kind="command", name=PurePosixPath(relative).stem, used=False))
                if relative in (".mcp.json", "mcp.json"):
                    servers = _json(file.data).get("mcpServers")
                    if isinstance(servers, dict):
                        parts.extend(Part(kind="mcp", name=str(key), used=False) for key in sorted(servers))
        encoded = "/".join(
            quote(x, safe="")
            for x in (repository.owner, repository.repo, "tree", repository.commit, *folder.split("/"))
        )
        identifier = hashlib.sha256(
            f"{repository.owner}/{repository.repo}/{repository.commit}/{kind}/{folder}".encode()
        ).hexdigest()
        candidate = Candidate(
            id=identifier,
            kind=kind,
            name=name,
            summary=_plain(meta.get("description")),
            source=Source(
                url="https://github.com/" + encoded.rstrip("/"),
                owner=repository.owner,
                repo=repository.repo,
                path=folder,
                commit=repository.commit,
                official=repository.official,
            ),
            stars=repository.stars,
            license=repository.license,
            updated_at=repository.updated_at,
            bytes=sum(len(f.data) for f in selected),
        )
        result.append(Found(candidate=candidate, files=selected, parts=tuple(parts)))
    return tuple(result)
