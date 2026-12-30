"""Chọn nội dung cố định cho một stage.

Chỉ rule có `key` được so tự động; mâu thuẫn giữa hai đoạn văn xuôi do người duyệt nội dung giải quyết.
"""

from collections.abc import Mapping
from typing import Literal

from pydantic import Field

from aegisflow.context.estimate import estimate
from aegisflow.contracts.base import Contract
from aegisflow.contracts.library import (
    LibraryBinding,
    LibraryCheck,
    LibraryFileTemplate,
    LibraryItem,
    LibraryKind,
    LibraryPolicy,
    LibraryReference,
    LibraryReleaseContent,
    LibraryRuleContent,
    LibraryScope,
)
from aegisflow.library.render import render
from aegisflow.library.scopes import matches_versions, scopes_for_path


class ResolutionError(ValueError):
    def __init__(
        self,
        code: Literal["digest_mismatch", "requires", "unknown_stack", "template", "conflict", "budget"],
        *,
        ids: tuple[str, ...] = (),
        paths: tuple[str, ...] = (),
        numbers: tuple[int, ...] = (),
    ):
        self.code, self.ids, self.paths, self.numbers = code, ids, paths, numbers
        super().__init__(code)


class ResolvedItem(Contract):
    reference: LibraryReference
    kind: LibraryKind
    scopes: tuple[LibraryScope, ...]
    text: str = Field(repr=False)
    tokens: int
    check_scope: str | None = None
    mode: str | None = None
    level: str | None = None  # chỉ rule có


class Omission(Contract):
    id: str
    reason: Literal[
        "stage_off",
        "version_unknown",
        "version_mismatch",
        "not_verified",
        "overridden",
        "budget",
        "revoked_rights",
        "revoked_outdated",
        "template_unavailable",
    ]
    scopes: tuple[LibraryScope, ...] = ()


class AvailableTemplate(Contract):
    id: str
    kind: str
    path_pattern: str
    scopes: tuple[LibraryScope, ...]


class PartTokens(Contract):
    part: str
    tokens: int


class Resolution(Contract):
    items: tuple[ResolvedItem, ...]
    omitted: tuple[Omission, ...]
    available_templates: tuple[AvailableTemplate, ...]
    parts: tuple[PartTokens, ...]
    total_tokens: int
    reason: Literal["stage_off"] | None = None
    unscoped_paths: tuple[str, ...] = ()  # đường dẫn không thuộc thư mục nào đã xác nhận


def _scope_key(scope: LibraryScope) -> tuple[str, str, tuple[tuple[str, str], ...]]:
    return scope.path, scope.stack_id, tuple(sorted(scope.versions.items()))


def _version(
    versions: Mapping[str, str], conditions: Mapping[str, str]
) -> Literal["version_unknown", "version_mismatch"] | None:
    if any(k not in versions for k in conditions):
        return "version_unknown"
    return None if matches_versions(versions, conditions) else "version_mismatch"


def resolve(
    content: LibraryReleaseContent,
    digest: str,
    binding: LibraryBinding,
    policy: LibraryPolicy,
    stage_id: str,
    paths: tuple[str, ...],
    templates: tuple[str, ...] = (),
    withheld: Mapping[str, Literal["rights", "outdated"]] = {},
) -> Resolution:
    if digest != policy.library_digest:
        raise ResolutionError("digest_mismatch")
    stacks = {s.metadata.id: s for s in content.stacks}
    for scope in binding.scopes:
        if scope.stack_id not in stacks:
            raise ResolutionError("unknown_stack", ids=(scope.stack_id,), paths=(scope.path,))
    seen: set[str] = set()
    visiting: set[str] = set()

    def visit(id: str) -> None:
        if id in visiting or id not in stacks:
            raise ResolutionError("requires", ids=(id,))
        if id in seen:
            return
        visiting.add(id)
        for dep in sorted(stacks[id].metadata.requires):
            visit(dep)
        visiting.remove(id)
        seen.add(id)

    for id in sorted(stacks):
        visit(id)
    stage = next((s for s in policy.stages if s.stage_id == stage_id), None)
    if stage is None:
        return Resolution(
            items=(),
            omitted=(
                Omission(id=stage_id, reason="stage_off"),
                *(Omission(id=id, reason="template_unavailable") for id in sorted(set(templates))),
            ),
            available_templates=(),
            parts=(),
            total_tokens=0,
            reason="stage_off",
        )
    unscoped: list[str] = []
    selected: list[LibraryScope] = [] if paths else list(binding.scopes)
    for path in sorted(set(paths)):
        # Một thư mục cha như `apps` gồm cả các app nằm trong nó.
        inside = [s for s in binding.scopes if path == "." or s.path.startswith(path.rstrip("/") + "/")]
        found = [*scopes_for_path(path, binding), *inside]
        if not found:
            unscoped.append(path)
        selected.extend(found)
    # Các stack cùng thư mục dùng chung map phiên bản đã xác nhận.
    folders: dict[str, dict[str, str]] = {}
    for s in binding.scopes:
        folders.setdefault(s.path, {}).update(s.versions)
    expanded: dict[tuple[str, str], LibraryScope] = {}

    def expand(s: LibraryScope) -> None:
        key = (s.path, s.stack_id)
        if key in expanded:
            return
        expanded[key] = LibraryScope(path=s.path, stack_id=s.stack_id, versions=folders[s.path])
        for dep in sorted(stacks[s.stack_id].metadata.requires):
            expand(LibraryScope(path=s.path, stack_id=dep, versions=folders[s.path]))

    for scope in sorted(selected, key=_scope_key):
        expand(scope)
    omissions: list[Omission] = []
    entries: dict[
        str, tuple[LibraryItem, list[LibraryScope], LibraryRuleContent | None, str | None, str | None]
    ] = {}
    available: dict[str, tuple[LibraryFileTemplate, list[LibraryScope]]] = {}

    def add(
        item: LibraryItem,
        scope: LibraryScope | None,
        rule: LibraryRuleContent | None = None,
        check_scope: str | None = None,
        mode: str | None = None,
    ) -> None:
        if item.kind not in stage.kinds:
            return
        if item.id in withheld:
            omissions.append(
                Omission(
                    id=item.id,
                    reason="revoked_rights" if withheld[item.id] == "rights" else "revoked_outdated",
                    scopes=(scope,) if scope else (),
                )
            )
            return
        if item.id not in entries:
            entries[item.id] = (item, [], rule, check_scope, mode)
        if scope is not None and scope not in entries[item.id][1]:
            entries[item.id][1].append(scope)

    foundation = {rule.prose.id for rule in content.foundation_rules}
    for rule in content.foundation_rules:
        add(rule.prose, None, rule)
    for scope in sorted(expanded.values(), key=_scope_key):
        stack = stacks[scope.stack_id]
        why = _version(scope.versions, stack.metadata.supports)
        if why:
            omissions.append(Omission(id=scope.stack_id, reason=why, scopes=(scope,)))
            continue
        for rule in stack.rules:
            add(rule.prose, scope, rule)
        for item in (stack.review, stack.syntax, stack.structure, *stack.test_templates.values()):
            if item is not None:
                add(item, scope)
        if "check" in stage.kinds:
            for item in stack.checks:
                if item.id in withheld:
                    add(item, scope)
                    continue
                check = LibraryCheck.model_validate_json(item.content)
                if check.receipt is None:
                    omissions.append(Omission(id=item.id, reason="not_verified", scopes=(scope,)))
                else:
                    add(item, scope, check_scope=check.scope, mode=check.mode)
        if "file_template" in stage.kinds:
            for item in stack.file_templates.values():
                if item.id in withheld:
                    omissions.append(
                        Omission(
                            id=item.id,
                            reason="revoked_rights" if withheld[item.id] == "rights" else "revoked_outdated",
                            scopes=(scope,),
                        )
                    )
                    continue
                template = LibraryFileTemplate.model_validate_json(item.content)
                why = _version(scope.versions, template.versions or {})
                if why:
                    omissions.append(Omission(id=item.id, reason=why, scopes=(scope,)))
                elif template.state == "draft":
                    omissions.append(Omission(id=item.id, reason="not_verified", scopes=(scope,)))
                else:
                    if item.id not in available:
                        available[item.id] = (template, [])
                    available[item.id][1].append(scope)
                    if item.id in templates:
                        add(item, scope)
    for id in sorted(set(templates)):
        if id not in available:
            omissions.append(Omission(id=id, reason="template_unavailable"))
    # Chỉ so sánh rule có cấu trúc trên cùng thư mục; thứ tự theo ID để kết quả không phụ thuộc thứ tự đọc.
    everywhere = {s.path for s in expanded.values()} or {"."}
    rules = [
        entries[id]
        for id in sorted(entries)
        if (rule := entries[id][2]) is not None and rule.metadata.key is not None
    ]
    for i, left in enumerate(rules):
        for right in rules[i + 1 :]:
            a, b = left[2], right[2]
            assert a is not None and b is not None
            if a.metadata.id not in entries or b.metadata.id not in entries:
                continue
            if a.metadata.key != b.metadata.key or a.metadata.value == b.metadata.value:
                continue
            paths_a = {s.path for s in left[1]}
            paths_b = {s.path for s in right[1]}
            # Rule nền không có scope: nó áp dụng ở mọi thư mục của stage.
            overlap = paths_a & paths_b if paths_a and paths_b else paths_a or paths_b or everywhere
            if not overlap:
                continue
            if a.metadata.level == b.metadata.level:
                raise ResolutionError(
                    "conflict",
                    ids=tuple(sorted((a.metadata.id, b.metadata.id))),
                    paths=tuple(sorted(overlap)),
                )
            loser, winner = (left, right) if a.metadata.level == "advisory" else (right, left)
            removed = tuple(s for s in (loser[1] or winner[1]) if s.path in overlap)
            loser[1][:] = [s for s in loser[1] or expanded.values() if s.path not in overlap]
            if not loser[1]:
                del entries[loser[0].id]
            omissions.append(
                Omission(id=loser[0].id, reason="overridden", scopes=tuple(sorted(removed, key=_scope_key)))
            )

    def size(
        entry: tuple[LibraryItem, list[LibraryScope], LibraryRuleContent | None, str | None, str | None],
    ) -> int:
        level = entry[2].metadata.level if entry[2] is not None else None
        return estimate(render(entry[0].id, entry[0].kind, entry[0].content, level))

    def part(
        entry: tuple[LibraryItem, list[LibraryScope], LibraryRuleContent | None, str | None, str | None],
    ) -> tuple[str, ...]:
        if entry[2] is not None and entry[0].id in foundation:
            return ("foundation",)
        return tuple(
            sorted(
                {
                    s.stack_id
                    + "@"
                    + ",".join(f"{k}={s.versions[k]}" for k in sorted(stacks[s.stack_id].metadata.supports))
                    for s in entry[1]
                }
            )
        )

    def totals() -> dict[str, int]:
        result: dict[str, int] = {}
        for entry in entries.values():
            for p in part(entry):
                result[p] = result.get(p, 0) + size(entry)
        return result

    # Mẫu file ở đây do plan gọi đích danh, nên ở lại lâu hơn mẫu test chung.
    drop_order = {"test_template": 0, "file_template": 1, "structure": 2, "syntax": 3, "rule": 4, "review": 5}
    while True:
        parts = totals()
        total = sum(size(e) for e in entries.values())
        bad = next(
            (
                (p, n, stage.foundation_tokens if p == "foundation" else stage.stack_tokens)
                for p, n in sorted(parts.items())
                if n > (stage.foundation_tokens if p == "foundation" else stage.stack_tokens)
            ),
            None,
        )
        if bad is None and total > stage.total_tokens:
            bad = ("total", total, stage.total_tokens)
        if bad is None:
            break
        candidates = [
            e
            for e in entries.values()
            if e[0].kind in drop_order
            and (e[2] is None or e[2].metadata.level == "advisory")
            and (bad[0] == "total" or bad[0] in part(e))
        ]
        if not candidates:
            raise ResolutionError("budget", ids=(bad[0],), numbers=(bad[1], bad[2]))
        entry = min(candidates, key=lambda e: (drop_order[e[0].kind], e[0].id))
        del entries[entry[0].id]
        omissions.append(
            Omission(id=entry[0].id, reason="budget", scopes=tuple(sorted(entry[1], key=_scope_key)))
        )
    items = tuple(
        ResolvedItem(
            reference=LibraryReference(
                release_digest=digest, item_id=e[0].id, item_digest=e[0].digest, kind=e[0].kind
            ),
            kind=e[0].kind,
            scopes=tuple(sorted(e[1], key=_scope_key)),
            text=e[0].content,
            tokens=size(e),
            check_scope=e[3],
            mode=e[4],
            level=e[2].metadata.level if e[2] is not None else None,
        )
        for e in sorted(entries.values(), key=lambda e: (e[0].kind, e[0].id))
    )
    return Resolution(
        items=items,
        omitted=tuple(
            sorted(omissions, key=lambda o: (o.id, o.reason, tuple(_scope_key(s) for s in o.scopes)))
        ),
        available_templates=tuple(
            AvailableTemplate(
                id=id, kind=t.kind, path_pattern=t.path_pattern, scopes=tuple(sorted(scopes, key=_scope_key))
            )
            for id, (t, scopes) in sorted(available.items())
        )
        if not templates
        else (),
        parts=tuple(PartTokens(part=p, tokens=n) for p, n in sorted(totals().items())),
        total_tokens=sum(i.tokens for i in items),
        unscoped_paths=tuple(unscoped),
    )
