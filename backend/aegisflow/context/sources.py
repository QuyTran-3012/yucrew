"""Thu thập file chỉ dẫn theo phạm vi."""

import fnmatch
import hashlib
import posixpath
import re

from pydantic import Field

from aegisflow.api.secret_filter import find_secrets
from aegisflow.context.source_tree import SourceRejected, SourceTree
from aegisflow.contracts.artifacts import RepoPath
from aegisflow.contracts.base import Contract

ROOT_INSTRUCTION_NAMES = ("AGENTS.md", "CLAUDE.md", "context.md", "memory.md")
NESTED_INSTRUCTION_NAMES = ROOT_INSTRUCTION_NAMES[:2]
CURRENT_STATE_DOCUMENTS = ("docs/architecture/current-state.md", "docs/design-system.md")


class SourceItem(Contract):
    path: RepoPath
    start: int
    end: int
    sha256: str
    reason: str
    required: bool
    text: str = Field(exclude=True, repr=False)


class SkippedSource(Contract):
    path: str
    reason: str
    required: bool


class SourceBundle(Contract):
    sha: str
    items: tuple[SourceItem, ...]
    skipped: tuple[SkippedSource, ...]


def _within(directory: str, allowed: str) -> bool:
    prefix = allowed.split("*")[0].split("?")[0]
    return (
        not prefix
        or prefix.startswith(directory + "/")
        or (prefix != allowed and (directory + "/").startswith(prefix))
        or fnmatch.fnmatch(directory + "/x", allowed)
    )


def collect(
    tree: SourceTree,
    allowed_paths: tuple[str, ...],
    stage_id: str,
    *,
    current_state: bool = True,
    current_state_required: bool = True,
) -> SourceBundle:
    del stage_id
    entries = tree.paths()
    paths = {entry.path for entry in entries}
    directories = sorted({entry.path.rpartition("/")[0] for entry in entries if "/" in entry.path})
    items: list[SourceItem] = []
    skipped: list[SkippedSource] = []
    seen: set[str] = set()

    def visit(
        path: str,
        required: bool,
        reason: str,
        depth: int,
        parent: str | None = None,
        *,
        follow_imports: bool = True,
    ) -> None:
        if path in seen:
            if required:
                for index, item in enumerate(items):
                    if item.path == path and not item.required:
                        items[index] = item.model_copy(update={"required": True})
                for index, missing in enumerate(skipped):
                    if missing.path == path and missing.reason != "import_outside":
                        skipped[index] = missing.model_copy(update={"required": True})
            return
        seen.add(path)
        if path not in paths:
            if parent is not None:
                raise SourceRejected("import_missing", parent)
            skipped.append(SkippedSource(path=path, reason="not_found", required=False))
            return
        try:
            data = tree.read(path)
        except SourceRejected as exc:
            skipped.append(SkippedSource(path=path, reason=exc.code, required=required))
            return
        if find_secrets(data):
            skipped.append(SkippedSource(path=path, reason="secret", required=required))
            return
        try:
            content = data.decode("utf-8")
        except UnicodeDecodeError:
            skipped.append(SkippedSource(path=path, reason="binary", required=required))
            return
        items.append(
            SourceItem(
                path=path,
                start=1,
                end=max(1, len(content.splitlines())),
                sha256=hashlib.sha256(data).hexdigest(),
                reason=reason,
                required=required,
                text=content,
            )
        )
        if depth >= 5 or not follow_imports:
            return
        fence: str | None = None
        for line in content.splitlines():
            match = re.match(r"^\s*(`{3,}|~{3,})", line)
            if match:
                marker = match.group(1)
                if fence is None:
                    fence = marker
                elif marker[0] == fence[0] and len(marker) >= len(fence):
                    fence = None
                continue
            if fence is not None or not line.startswith("@") or line != line.strip():
                continue
            target = line[1:]
            resolved = posixpath.normpath(posixpath.join(posixpath.dirname(path), target))
            if (
                not target
                or target.startswith(("/", "~"))
                or re.search(r"[a-zA-Z][a-zA-Z0-9+.-]*://", target)
                or resolved == ".."
                or resolved.startswith("../")
            ):
                skipped.append(SkippedSource(path=path, reason="import_outside", required=False))
                continue
            visit(resolved, True, "import", depth + 1, path)

    for name in ROOT_INSTRUCTION_NAMES:
        visit(name, name in ("AGENTS.md", "CLAUDE.md"), "instruction", 0)
    if current_state and current_state_required:
        # Giữ thứ tự và chuỗi import của snapshot vốn đã yêu cầu các file này.
        for name in CURRENT_STATE_DOCUMENTS:
            if name in paths:
                visit(name, True, "instruction", 0)
    for directory in directories:
        if any(_within(directory, allowed) for allowed in allowed_paths):
            for name in NESTED_INSTRUCTION_NAMES:
                visit(f"{directory}/{name}", True, "instruction", 0)
    if current_state and not current_state_required:
        for name in CURRENT_STATE_DOCUMENTS:
            if name in paths:
                # Tài liệu tự tìm là ngữ cảnh tùy chọn, không mở thêm chuỗi import bắt buộc.
                # Nếu AGENTS đã dẫn tới file này thì visit ở trên vẫn giữ yêu cầu cũ.
                visit(name, False, "instruction", 0, follow_imports=False)
    return SourceBundle(sha=tree.sha, items=tuple(items), skipped=tuple(skipped))
