"""Kiểm tra giới hạn ghi và dẫn chứng cho tài liệu hiện trạng repo.

Mỗi đoạn văn, mục danh sách hoặc hàng của bảng phải có ít nhất một dẫn chứng theo dạng
`[path/to/file:12-18]`. Dẫn chứng có thể thêm `@<commit>`; nếu có thì phải trùng commit
đang kiểm. Chỉ tiêu đề, khối mã, hàng đầu của bảng và phần dưới tiêu đề đề xuất
(`## Proposals`, kể cả tiêu đề con của nó) được miễn, nên đổi tên mục không né được kiểm.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Literal

from aegisflow.context.source_tree import SourceRejected, SourceTree
from aegisflow.contracts.base import Contract
from aegisflow.delivery.git import GitFailed, run_git

MAX_TREE_FILES = 50_000
MAX_TREE_BYTES = 12 * 1024 * 1024
MAX_DOCUMENT_BYTES = 1024 * 1024
MAX_MARKDOWN_BYTES = 2 * 1024 * 1024
MAX_CITATIONS = 2_000
CHECK_SECONDS = 20

_DEFAULTS = ("docs/architecture/current-state.md", "docs/design-system.md")
# Known equivalent documents, matched case-insensitively by complete repository path.
_EQUIVALENTS = {
    "architecture": frozenset(
        {
            "docs/architecture/current-state.md",
            "docs/architecture/overview.md",
            "docs/architecture/readme.md",
            "docs/architecture.md",
            "docs/system-architecture.md",
            "architecture.md",
            "architecture/readme.md",
            "docs/technical-overview.md",
        }
    ),
    "design": frozenset(
        {
            "docs/design-system.md",
            "docs/design-system/readme.md",
            "design-system.md",
            "design-system/readme.md",
            "docs/ui/design-system.md",
        }
    ),
}
_CITATION = re.compile(r"\[([^\]\n]+):([1-9][0-9]*)(?:-([1-9][0-9]*))?(?:@([0-9a-fA-F]{8,40}))?\]")
_PROPOSAL_HEADINGS = frozenset({"proposals", "proposal", "đề xuất"})
_VARIANT_HEADINGS = frozenset({"same behavior in several ways", "code làm cùng việc theo nhiều cách"})


class Targets(Contract):
    write: tuple[str, ...]
    existing: tuple[str, ...]
    code: str | None = None


class GitTree(Contract):
    repo: Path
    commit: str
    kind: Literal["commit", "tree"] = "commit"


class CurrentStateError(ValueError):
    def __init__(self, code: str, path: str | None = None):
        self.code = code
        self.path = path
        super().__init__(code if path is None else f"{code}: {path}")


def _safe_path(value: str) -> bool:
    path = Path(value)
    return (
        bool(value)
        and not path.is_absolute()
        and "\\" not in value
        and all(part not in ("", ".", "..") for part in value.split("/"))
        and len(value.encode("utf-8")) <= 512
    )


def documents(tree_paths: tuple[str, ...] | list[str]) -> Targets:
    """Return default documentation paths that do not already have known equivalents."""
    if len(tree_paths) > MAX_TREE_FILES:
        raise CurrentStateError("tree_too_large")
    normalized: dict[str, str] = {}
    for path in tree_paths:
        if not isinstance(path, str) or not _safe_path(path):
            continue
        normalized.setdefault(path.casefold(), path)
    existing: list[str] = []
    write: list[str] = []
    for default, kind in ((_DEFAULTS[0], "architecture"), (_DEFAULTS[1], "design")):
        match = next(
            (normalized[name.casefold()] for name in _EQUIVALENTS[kind] if name.casefold() in normalized),
            None,
        )
        if match is None:
            write.append(default)
        else:
            existing.append(match)
    return Targets(
        write=tuple(write), existing=tuple(existing), code="documents_exist" if not write else None
    )


def _tree_entries(tree: GitTree, deadline: float) -> dict[str, tuple[int, str]]:
    if time.monotonic() > deadline:
        raise CurrentStateError("check_timeout")
    if not re.fullmatch(r"[0-9a-f]{40}", tree.commit):
        raise CurrentStateError("invalid_commit")
    try:
        raw = run_git(
            tree.repo,
            "ls-tree",
            "-r",
            "-z",
            "--full-tree",
            tree.commit + "^{" + tree.kind + "}",
            timeout=max(1, int(deadline - time.monotonic())),
            max_bytes=MAX_TREE_BYTES,
        )
    except GitFailed as exc:
        raise CurrentStateError("tree_unavailable") from exc
    records = raw.split(b"\0")
    if records[-1] != b"":
        raise CurrentStateError("tree_invalid")
    records.pop()
    if len(records) > MAX_TREE_FILES:
        raise CurrentStateError("tree_too_large")
    result: dict[str, tuple[int, str]] = {}
    for record in records:
        try:
            metadata, raw_path = record.split(b"\t", 1)
            mode, _kind, oid = metadata.split(b" ")
            path = raw_path.decode("utf-8")
            mode_int = int(mode, 8)
            digest = oid.decode("ascii")
        except (ValueError, UnicodeDecodeError):
            raise CurrentStateError("tree_invalid") from None
        if not _safe_path(path):
            raise CurrentStateError("tree_path_invalid", path[:100])
        result[path] = (mode_int, digest)
    return result


def _validate_target_file(
    tree: GitTree, path: str, current: tuple[int, str], previous: tuple[int, str] | None, deadline: float
) -> None:
    mode, _oid = current
    if mode == 0o120000:
        raise CurrentStateError("symlink", path)
    if mode == 0o160000:
        raise CurrentStateError("submodule", path)
    if mode not in (0o100644, 0o100755):
        raise CurrentStateError("not_regular_file", path)
    if (previous[0] if previous else 0o100644) != mode:
        raise CurrentStateError("mode_changed", path)
    try:
        content = SourceTree(tree.repo, tree.commit, object_kind=tree.kind, deadline=deadline).read(
            path, MAX_DOCUMENT_BYTES
        )
        content.decode("utf-8")
    except SourceRejected as exc:
        if exc.code == "git_failed" and time.monotonic() >= deadline:
            raise CurrentStateError("check_timeout", path) from None
        code = {"too_large": "document_too_large", "binary": "document_binary"}.get(
            exc.code, "document_unreadable"
        )
        raise CurrentStateError(code, path) from None
    except UnicodeDecodeError:
        raise CurrentStateError("document_not_utf8", path) from None
    if time.monotonic() > deadline:
        raise CurrentStateError("check_timeout", path)


def check_write_scope(before: GitTree, after: GitTree, targets: Targets) -> None:
    """Verify that a candidate commit changes only bounded regular UTF-8 target documents."""
    deadline = time.monotonic() + CHECK_SECONDS
    allowed = set(targets.write)
    if any(not _safe_path(path) for path in allowed):
        raise CurrentStateError("target_path_invalid")
    old = _tree_entries(before, deadline)
    new = _tree_entries(after, deadline)
    for target in allowed:
        if any(path.startswith(target + "/") for path in old.keys() | new.keys()):
            raise CurrentStateError("target_not_file", target)
        current = new.get(target)
        if current is not None:
            _validate_target_file(after, target, current, old.get(target), deadline)
    for path in sorted(old.keys() | new.keys()):
        previous = old.get(path)
        current = new.get(path)
        if previous == current:
            continue
        if path not in allowed:
            raise CurrentStateError("deletion" if current is None else "out_of_scope", path)
        if current is None:
            raise CurrentStateError("deletion", path)


def _stripped_lines(text: str) -> tuple[str, ...]:
    result = []
    in_fence = False
    fence = ""
    for line in text.splitlines():
        match = re.match(r"^\s*(`{3,}|~{3,})", line)
        if match:
            marker = match.group(1)[0]
            if not in_fence:
                in_fence, fence = True, marker
            elif marker == fence:
                in_fence, fence = False, ""
            result.append("")
        else:
            result.append("" if in_fence else line)
    return tuple(result)


def _without_inline_code_and_links(text: str) -> str:
    text = re.sub(r"`+[^`]*`+", "", text)
    return re.sub(r"\[[^\]]*\]\([^)]*\)", "", text)


def _heading(line: str) -> tuple[int, str] | None:
    match = re.match(r"^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$", line)
    return (len(match.group(1)), match.group(2).strip().casefold()) if match else None


def check_citations(text: str, repo: Path, commit: str) -> None:
    """Validate the citation of every statement outside a `Proposals` section.

    Fenced code is ignored. A paragraph, a list item or a table row is one statement and
    must contain a citation. Citations use `[path:12-18]` and may
    bind explicitly to a commit with `[path:12-18@<40-hex-commit>]`.
    """
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise CurrentStateError("invalid_commit")
    if len(text.encode("utf-8")) > MAX_MARKDOWN_BYTES:
        raise CurrentStateError("document_too_large")
    deadline = time.monotonic() + CHECK_SECONDS
    tree = SourceTree(repo, commit, deadline=deadline)
    cache: dict[str, int] = {}
    citation_count = 0
    proposal: int | None = None  # mức của tiêu đề đề xuất đang mở
    previous = ""
    paragraph: list[str] = []
    paragraph_line: int | None = None

    def flush() -> None:
        nonlocal citation_count, paragraph_line
        if not paragraph or proposal is not None:
            paragraph.clear()
            paragraph_line = None
            return
        statement = _without_inline_code_and_links(" ".join(line.strip() for line in paragraph))
        if not statement.strip():
            paragraph.clear()
            paragraph_line = None
            return
        citations = tuple(_CITATION.finditer(statement))
        if not citations:
            raise CurrentStateError("citation_missing", f"line {paragraph_line}")
        for citation in citations:
            citation_count += 1
            if citation_count > MAX_CITATIONS:
                raise CurrentStateError("too_many_citations")
            if time.monotonic() > deadline:
                raise CurrentStateError("check_timeout")
            path, start_raw, end_raw, named_commit = citation.groups()
            if named_commit is not None and named_commit.lower() != commit.lower():
                raise CurrentStateError("citation_commit_mismatch", path)
            if not _safe_path(path):
                raise CurrentStateError("citation_path_invalid", path)
            start = int(start_raw)
            end = int(end_raw) if end_raw is not None else start
            if end < start:
                raise CurrentStateError("citation_range_reversed", path)
            if path not in cache:
                try:
                    content = tree.read(path, MAX_DOCUMENT_BYTES)
                except SourceRejected as exc:
                    code = {
                        "path_missing": "citation_path_missing",
                        "binary": "citation_binary",
                        "too_large": "citation_file_too_large",
                        "symlink": "citation_binary",
                        "submodule": "citation_binary",
                        "protected": "citation_path_invalid",
                    }.get(exc.code, "citation_unreadable")
                    raise CurrentStateError(code, path) from None
                try:
                    cache[path] = len(content.decode("utf-8").splitlines())
                except UnicodeDecodeError:
                    raise CurrentStateError("citation_binary", path) from None
            if end > cache[path]:
                raise CurrentStateError("citation_line_out_of_range", path)
        paragraph.clear()
        paragraph_line = None

    for line_number, line in enumerate(_stripped_lines(text), start=1):
        heading = _heading(line)
        if heading is not None:
            flush()
            level, name = heading
            if proposal is None or level <= proposal:
                proposal = level if name in _PROPOSAL_HEADINGS else None
            previous = ""
            continue
        if not line.strip():
            flush()
            continue
        if re.match(r"^\s{0,3}#{1,6}\s", line) or re.match(r"^\s*[-*+]\s*$", line):
            flush()
            continue
        row = line.lstrip().startswith("|")
        if row and re.fullmatch(r"[\s|:-]+", line):
            paragraph.clear()  # hàng kẻ của bảng: hàng ngay trên là tiêu đề cột
            paragraph_line = None
            continue
        if row or previous.startswith("|") or re.match(r"^\s*(?:[-*+]|\d+[.)])\s+", line):
            flush()
        if not paragraph:
            paragraph_line = line_number
        paragraph.append(line)
        previous = line.lstrip()
    flush()


def check_variants(text: str) -> None:
    """Require each listed repeated implementation to name two places and a proposal."""
    if len(text.encode("utf-8")) > MAX_MARKDOWN_BYTES:
        raise CurrentStateError("document_too_large")
    section = False
    for line_number, line in enumerate(_stripped_lines(text), start=1):
        heading = _heading(line)
        if heading is not None:
            section = heading[1] in _VARIANT_HEADINGS
            continue
        if not section or not re.match(r"^\s*(?:[-*+]|\d+[.)])\s+", line):
            continue
        paths = re.findall(r"(?<!\S)(?:[^\s;'()]+/)*[^\s;'()/]+\.[A-Za-z0-9]+", line.replace("`", ""))
        has_proposal = bool(re.search(r"\b(?:propose|proposal|recommend)\b|đề xuất", line, re.IGNORECASE))
        if len(set(path.strip() for path in paths)) < 2 or not has_proposal:
            raise CurrentStateError("variant_incomplete", f"line {line_number}")
