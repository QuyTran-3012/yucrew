import hashlib
import json
import os
import re
import stat
from collections import OrderedDict
from collections.abc import Mapping
from pathlib import Path
from threading import Lock
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.engine import Connection

from aegisflow.api.secret_filter import find_secrets
from aegisflow.contracts.base import Contract, FrozenMap, canonical_json, digest_of
from aegisflow.contracts.library import (
    LibraryCase,
    LibraryCheck,
    LibraryFileTemplate,
    LibraryItem,
    LibraryKind,
    LibraryReleaseContent,
    LibraryRule,
    LibraryRuleContent,
    LibrarySource,
    LibraryStack,
    LibraryStackContent,
)
from aegisflow.db.tables import library_release

Code = Literal[
    "read_error",
    "symlink",
    "file_type",
    "limit",
    "invalid_utf8",
    "cr_bytes",
    "secret",
    "digest_mismatch",
    "invalid",
    "missing",
    "unknown_file",
    "path_missing",
    "duplicate_id",
    "id_folder",
    "requires",
    "source_missing",
    "receipt_missing",
    "receipt_changed",
    "receipt_invalid",
    "receipt_failed",
    "receipt_stale",
    "library_revoked",
    "unknown_stack",
    "cases_not_proven",
    "not_verified",
    "stale",
]


class LibraryError(Exception):
    def __init__(self, code: Code, path: str | None = None):
        self.code = code
        self.path = path
        super().__init__(code)


class LibraryFiles(Contract):
    files: FrozenMap[str, str]
    digest: str


class ItemReference(Contract):
    id: str
    digest: str
    kind: LibraryKind
    source_digests: tuple[str, ...]
    parent_digests: tuple[str, ...]


def _excluded(path: str) -> bool:
    return bool(
        set(path.split("/")) & {"receipt", "receipts", "cache", ".cache", "output", "outputs"}
    ) or bool(re.search(r"(^|/)release\.(json|yaml)$", path))


def _digest(files: Mapping[str, str]) -> str:
    records = []
    for path in sorted(files, key=lambda p: p.encode("utf-8")):
        if not _excluded(path):
            h = hashlib.sha256(files[path].encode("utf-8")).hexdigest()
            records.append(f"{path}\0{h}\n".encode())
    return hashlib.sha256(b"".join(records)).hexdigest()


def read_library(root: Path) -> LibraryFiles:
    files: dict[str, str] = {}
    total = 0
    count = 0
    try:
        # Nơi cài có thể nằm dưới symlink; từ thư mục gốc của Library trở xuống thì không.
        path = root.absolute()
        path = path.parent.resolve() / path.name
        fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
        try:
            for part in path.parts[1:]:
                next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = next_fd

            def walk(directory: int, prefix: str) -> None:
                nonlocal total, count
                for name in os.listdir(directory):
                    rel = f"{prefix}/{name}" if prefix else name
                    st = os.stat(name, dir_fd=directory, follow_symlinks=False)
                    if stat.S_ISLNK(st.st_mode):
                        raise LibraryError("symlink", rel)
                    if stat.S_ISDIR(st.st_mode):
                        child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                        try:
                            walk(child, rel)
                        finally:
                            os.close(child)
                        continue
                    if not stat.S_ISREG(st.st_mode):
                        raise LibraryError("file_type", rel)
                    if _excluded(rel):  # receipt, cache: không thuộc bản phát hành nên không đọc
                        continue
                    count += 1
                    if count > 4096 or st.st_size > 1048576:
                        raise LibraryError("limit", rel)
                    child = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
                    try:
                        if not stat.S_ISREG(os.fstat(child).st_mode):
                            raise LibraryError("file_type", rel)
                        with os.fdopen(child, "rb", closefd=False) as stream:
                            data = stream.read(1048577)
                    finally:
                        os.close(child)
                    total += len(data)
                    if len(data) > 1048576 or total > 8 * 1048576:
                        raise LibraryError("limit", rel)
                    if b"\r" in data:
                        raise LibraryError("cr_bytes", rel)
                    if find_secrets(data) or find_secrets(rel.encode()):
                        raise LibraryError("secret", rel)
                    try:
                        value = data.decode("utf-8")
                    except UnicodeError:
                        raise LibraryError("invalid_utf8", rel) from None
                    files[rel] = value

            walk(fd, "")
        finally:
            os.close(fd)
    except LibraryError:
        raise
    except (OSError, UnicodeError, RecursionError):
        raise LibraryError("read_error") from None
    return LibraryFiles(files=files, digest=_digest(files))


def _item(id: str, kind: LibraryKind, content: str) -> LibraryItem:
    data = {"id": id, "kind": kind, "content": content}
    return LibraryItem(
        id=id, kind=kind, content=content, digest=hashlib.sha256(canonical_json(data)).hexdigest()
    )


def _rules(text: str) -> tuple[LibraryRuleContent, ...]:
    sections = re.split(r"(?=^###\s+.+$)", text, flags=re.M)
    result = []
    if len(sections) == 1 and text.strip():
        raise LibraryError("invalid")
    for section in sections[1:]:
        if not section.strip():
            continue
        match = re.fullmatch(r"(### [^\n]+\n)\s*```json library-rule\s*\n(.*?)\n```\s*\n(.*)", section, re.S)
        if match is None:
            raise LibraryError("invalid")
        rule = LibraryRule.model_validate(json.loads(match[2]))
        result.append(
            LibraryRuleContent(
                metadata=rule,
                metadata_digest=digest_of(rule),
                prose=_item(rule.id, "rule", match[1] + match[3]),
            )
        )
    return tuple(result)


def parse(files: Mapping[str, str], digest: str) -> LibraryReleaseContent:
    try:
        if _digest(files) != digest:
            raise LibraryError("digest_mismatch")
        total = 0
        if len(files) > 4096:
            raise LibraryError("limit")
        for path, value in files.items():
            if (
                not isinstance(path, str)
                or not isinstance(value, str)
                or not path
                or path.startswith("/")
                or "\\" in path
                or any(part in ("", ".", "..") for part in path.split("/"))
                or any(ord(char) < 32 or ord(char) == 127 for char in path)
                or _excluded(path)
            ):
                raise LibraryError("invalid")
            data = value.encode("utf-8")
            total += len(data)
            if len(data) > 1048576 or total > 8 * 1048576:
                raise LibraryError("limit")
            if b"\r" in data:
                raise LibraryError("cr_bytes")
            if find_secrets(data) or find_secrets(path.encode("utf-8")):
                raise LibraryError("secret")
        return _parse(files)
    except LibraryError:
        raise
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
        raise LibraryError("invalid") from None


def _parse(files: Mapping[str, str]) -> LibraryReleaseContent:
    used = {"format.json", "foundation/rules.md"}
    format_version = json.loads(files["format.json"])["format_version"]
    foundation = _rules(files["foundation/rules.md"])
    stacks: list[LibraryStackContent] = []
    manifests = sorted(
        (p for p in files if re.fullmatch(r"stacks/[^/]+/stack\.yaml", p)), key=lambda p: p.encode()
    )
    for manifest in manifests:
        prefix = manifest.rsplit("/", 1)[0] + "/"
        folder = prefix.split("/")[1]
        stack = LibraryStack.model_validate(json.loads(files[manifest]))
        if stack.id != folder:
            raise LibraryError("id_folder", manifest)
        used.add(manifest)

        def get(path: str, base: str = prefix) -> str:
            full = base + path
            if full not in files:
                raise LibraryError("path_missing", full)
            used.add(full)
            return files[full]

        rules = tuple(rule for path in stack.rule_paths for rule in _rules(get(path)))
        review = _item(stack.id + "-review", "review", get(stack.review_path))
        checks = []
        for obj in json.loads(get(stack.checks_path)):
            check = LibraryCheck.model_validate(obj)
            for path in (*check.positive, *check.negative, *check.exceptions):
                get(path)
            if not set(check.rule_ids) <= {rule.metadata.id for rule in (*foundation, *rules)}:
                raise LibraryError("invalid", prefix + stack.checks_path)
            checks.append(_item(check.id, "check", canonical_json(check.model_dump(mode="json")).decode()))
        cases = []
        case_files = sorted(p for p in files if re.fullmatch(re.escape(prefix) + r"cases/[0-9]{2}\.json", p))
        for path in case_files:
            used.add(path)
            case = LibraryCase.model_validate(json.loads(files[path]))
            if stack.id not in case.stacks:
                raise LibraryError("invalid", path)
            test = get(case.test_template) if case.test_template else None
            value = {"case": case.model_dump(mode="json"), "test": test}
            cases.append(_item(case.id, "case", canonical_json(value).decode()))
        if set(stack.cases) != {x.id for x in cases} or len(stack.cases) != len(cases):
            raise LibraryError("invalid", manifest)
        templates = {}
        for path in stack.file_templates or ():
            template = LibraryFileTemplate.model_validate(json.loads(get(path)))
            get(template.test)
            helper_prefix = prefix + template.test.removesuffix(".test.mjs") + ".app/"
            for helper in files:
                if helper.startswith(helper_prefix):
                    used.add(helper)
            templates[path] = _item(
                template.id, "file_template", canonical_json(template.model_dump(mode="json")).decode()
            )
        for path in stack.test_templates:
            helper_prefix = prefix + re.sub(r"(\.(test|spec))?\.[a-z]+$", "", path) + ".app/"
            used.update(helper for helper in files if helper.startswith(helper_prefix))
        tests = {
            path: _item(f"{stack.id}-test-{i}", "test_template", get(path))
            for i, path in enumerate(stack.test_templates, 1)
        }
        syntax = _item(stack.id + "-syntax", "syntax", get(stack.syntax_path)) if stack.syntax_path else None
        structure = (
            _item(stack.id + "-structure", "structure", get(stack.structure_path))
            if stack.structure_path
            else None
        )
        stacks.append(
            LibraryStackContent(
                metadata=stack,
                metadata_digest=digest_of(stack),
                rules=rules,
                review=review,
                checks=tuple(checks),
                cases=tuple(cases),
                syntax=syntax,
                structure=structure,
                file_templates=templates,
                test_templates=tests,
            )
        )
    for path in files:
        if path not in used and not _excluded(path):
            raise LibraryError("unknown_file", path)
    by_id = {s.metadata.id: s for s in stacks}
    state: dict[str, int] = {}

    def visit(id: str) -> None:
        if id not in by_id or state.get(id) == 1:
            raise LibraryError("requires")
        if state.get(id) == 2:
            return
        state[id] = 1
        for dependency in by_id[id].metadata.requires:
            visit(dependency)
        state[id] = 2

    for id in by_id:
        visit(id)
    release = LibraryReleaseContent(
        format_version=format_version, foundation_rules=foundation, stacks=tuple(stacks)
    )
    items = [rule.prose for rule in foundation]
    for stack in stacks:
        items.extend(rule.prose for rule in stack.rules)
        items.extend((stack.review, *stack.checks, *stack.cases))
        items.extend(stack.file_templates.values())
        items.extend(stack.test_templates.values())
        items.extend(item for item in (stack.syntax, stack.structure) if item is not None)
    if len({item.id for item in items}) != len(items):
        raise LibraryError("duplicate_id")
    return release


def references(content: LibraryReleaseContent) -> tuple[ItemReference, ...]:
    try:
        return _references(content)
    except LibraryError:
        raise
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
        raise LibraryError("invalid") from None


def _references(content: LibraryReleaseContent) -> tuple[ItemReference, ...]:
    result: list[ItemReference] = []
    seen: set[str] = set()

    def add(item: LibraryItem, sources: tuple[str, ...], parents: tuple[str, ...] = ()) -> None:
        if item.id in seen:
            raise LibraryError("duplicate_id")
        if not sources:
            raise LibraryError("source_missing")
        seen.add(item.id)
        result.append(
            ItemReference(
                id=item.id,
                digest=item.digest,
                kind=item.kind,
                source_digests=tuple(sorted(set(sources))),
                parent_digests=tuple(sorted(set(parents))),
            )
        )

    def provenance(sources: tuple[LibrarySource, ...]) -> tuple[tuple[str, ...], tuple[str, ...]]:
        return (
            tuple(s.source_digest for s in sources if s.source_digest),
            tuple(s.parent_digest for s in sources if s.parent_digest),
        )

    for rule in content.foundation_rules:
        add(rule.prose, *provenance(rule.metadata.sources))
    for stack in content.stacks:
        rules = {rule.metadata.id: rule for rule in (*content.foundation_rules, *stack.rules)}
        own = tuple(stack.metadata.source_digests.values())

        def traced(item: LibraryItem, sources: tuple[LibrarySource, ...], own: tuple[str, ...] = own) -> None:
            # Nguồn web không có mã băm: mục đó đi theo mọi nguồn của stack, để rút nguồn vẫn tới được nó.
            digests, parents = provenance(sources)
            add(item, digests or own, parents)

        for rule in stack.rules:
            traced(rule.prose, rule.metadata.sources)
        for item in (stack.review, stack.syntax, stack.structure, *stack.test_templates.values()):
            if item is not None:
                add(item, own)
        for item in stack.checks:
            check = LibraryCheck.model_validate_json(item.content)
            sources = tuple(
                source for id in check.rule_ids for source in provenance(rules[id].metadata.sources)[0]
            )
            parents = tuple(
                parent for id in check.rule_ids for parent in provenance(rules[id].metadata.sources)[1]
            )
            # Check không gắn rule nào vẫn phải truy được nguồn: lấy mọi nguồn của stack.
            add(item, sources or own, parents)
        for item in stack.cases:
            case = LibraryCase.model_validate(json.loads(item.content)["case"])
            traced(item, case.sources)
        for item in stack.file_templates.values():
            template = LibraryFileTemplate.model_validate_json(item.content)
            traced(item, template.sources)
    return tuple(result)


_cache: OrderedDict[str, LibraryReleaseContent] = OrderedDict()
_cache_lock = Lock()


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


def load(row_or_connection: Any, digest: str) -> LibraryReleaseContent:
    """Cache chỉ giữ nội dung; trạng thái và thu hồi phải kiểm lại mỗi lần dùng."""
    row = row_or_connection
    if isinstance(row, Connection):
        row = row.execute(select(library_release).where(library_release.c.digest == digest)).first()
    if row is None:
        raise LibraryError("missing")
    try:
        if (
            row.digest != digest
            or not isinstance(row.content, dict)
            or set(row.content) != {"files"}
            or not isinstance(row.content["files"], dict)
        ):
            raise LibraryError("invalid")
        files = row.content["files"]
        if _digest(files) != digest:
            raise LibraryError("digest_mismatch")
        if any(_excluded(path) for path in files):
            raise LibraryError("invalid")
        with _cache_lock:
            if digest not in _cache:
                _cache[digest] = parse(files, digest)
                if len(_cache) > 4:
                    _cache.popitem(last=False)
            _cache.move_to_end(digest)
            return _cache[digest]
    except LibraryError:
        raise
    except (ValueError, TypeError, AttributeError, KeyError, RecursionError, OverflowError):
        raise LibraryError("invalid") from None


def source_pairs(content: LibraryReleaseContent) -> tuple[tuple[str, str], ...]:
    """Giữ từng cạnh nguồn và bản chép, không ghép các nguồn cùng mục."""
    sources = [source for rule in content.foundation_rules for source in rule.metadata.sources]
    for stack in content.stacks:
        sources.extend(source for rule in stack.rules for source in rule.metadata.sources)
        for item in stack.cases:
            sources.extend(LibraryCase.model_validate(json.loads(item.content)["case"]).sources)
        for item in stack.file_templates.values():
            sources.extend(LibraryFileTemplate.model_validate_json(item.content).sources)
    return tuple(
        sorted({(s.parent_digest, s.source_digest) for s in sources if s.parent_digest and s.source_digest})
    )
