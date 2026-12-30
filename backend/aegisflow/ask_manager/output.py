"""Kiểm và lọc trọn câu trả lời; không nhận delta từ model."""

import html
import json
import re
import unicodedata
from collections.abc import Mapping
from typing import Annotated, Literal
from urllib.parse import unquote

from pydantic import Field, ValidationError

from aegisflow.ask_manager.sources import Source
from aegisflow.ask_manager.tool_types import ToolResult
from aegisflow.context.projection import mask_secrets
from aegisflow.contracts.base import Contract


class Finding(Contract):
    kind: Literal["finding", "maybe"]
    text: str
    refs: tuple[str, ...] = ()


class Table(Contract):
    kind: Literal["table"]
    result: Annotated[int, Field(strict=True, ge=0)]
    title: str | None = None


class Draft(Contract):
    kind: Literal["draft"]
    text: str
    reason: Literal["secret", "unstable"] | None = None


class Open(Contract):
    kind: Literal["open"]
    screen: Literal["requests", "run", "manager", "fleet", "registry", "cost", "accounts", "audit"]
    ref: str | None = None


Block = Annotated[Finding | Table | Draft | Open, Field(discriminator="kind")]


class RawAnswer(Contract):
    blocks: tuple[Block, ...]


class Answer(Contract):
    blocks: tuple[Block, ...]
    sources: tuple[Source, ...]
    no_source: bool


class UsedCall(Contract):
    name: str
    args: Mapping[str, object]
    digest: str
    tokens: int = 0  # ước lượng phần hàm này thêm vào mỗi lượt gọi sau đó, để đo kho RAG


class StoredAnswer(Answer):
    prompt: str | None = None
    results: tuple[ToolResult, ...] = ()
    calls: tuple[UsedCall, ...] = ()
    refs: Mapping[str, Source] = {}  # mã trong các khối → nguồn; mã chỉ có nghĩa trong câu này


def stored(
    answer: Answer,
    results: tuple[ToolResult, ...],
    calls: tuple[UsedCall, ...],
    refs: Mapping[str, Source],
) -> StoredAnswer:
    """Chỉ giữ bảng được hiển thị và đánh lại chỉ số theo thứ tự xuất hiện."""
    named = {ref for b in answer.blocks if isinstance(b, Finding) for ref in b.refs}
    named |= {b.ref for b in answer.blocks if isinstance(b, Open) and b.ref is not None}
    indices = tuple(dict.fromkeys(b.result for b in answer.blocks if isinstance(b, Table)))
    blocks = tuple(
        b.model_copy(update={"result": indices.index(b.result)}) if isinstance(b, Table) else b
        for b in answer.blocks
    )
    return StoredAnswer(
        blocks=blocks,
        sources=answer.sources,
        no_source=answer.no_source,
        results=tuple(results[i] for i in indices),
        calls=calls,
        refs={ref: refs[ref] for ref in sorted(named)},
    )


def _pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate")
        result[key] = value
    return result


def _constant(_: str) -> None:
    raise ValueError("constant")


def parse(raw: str) -> RawAnswer | None:
    """Chỉ nhận một object JSON, sâu tối đa 16 tầng, không lộ lỗi dữ liệu."""
    try:
        if len(raw.encode("utf-8")) > 65536:
            return None
        text = raw.strip()
        fence = re.fullmatch(r"```json\s*\n(.*?)\n```", text, re.S | re.I)
        if fence:
            text = fence[1]
        value = json.loads(text, object_pairs_hook=_pairs, parse_constant=_constant)
        pending = [(value, 0)]
        while pending:
            item, depth = pending.pop()
            if depth > 16:
                return None
            children = item.values() if isinstance(item, dict) else item if isinstance(item, list) else ()
            pending.extend((child, depth + 1) for child in children)
        return RawAnswer.model_validate(value)
    except (ValueError, TypeError, RecursionError, UnicodeError, ValidationError):
        return None


def _visible(text: str) -> str:
    return "".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cf", "Cs") or c in "\n\t")


# Chỉ lược đồ thật mới bị bỏ: "REQ-128: failed" và "12:30" là chữ thường. Độ dài lược đồ có trần để
# chuỗi dài không làm biểu thức chạy theo bình phương.
_URL = re.compile(
    r"(?:(?<![a-z0-9+.-])[a-z][a-z0-9+.-]{0,30}\s*:\s*//|://"
    r"|(?<![a-z0-9])(?:javascript|vbscript|data|file|blob|mailto|tel|sms|about|view-source)\s*:(?=\S)"
    r"|(?<![a-z0-9])www\.)[^\s<>\[\]]*",
    re.I,
)
_TAG = re.compile(r"<[/!?a-z][^<>]*>", re.I)
_OPEN_TAG = re.compile(r"<(?=[/!?a-z])", re.I)
_INPUT = 32_000
_LINK = re.compile(r"!?\[([^\[\]]*)\]\([^()]*\)")
_REF = re.compile(r"(!?)\[([^\[\]]*)\]\s*\[[^\[\]]*\]")


def _links(text: str, *, keep_brackets: bool = False) -> str:
    if text in ("[withheld: secret]", "[withheld: unstable]"):
        return text
    text = re.sub(r"(?m)^\s{0,3}\[[^\]\n]+\]:[^\n]*(?:\n|$)", "", text)
    text = re.sub(r"!\[[^\[\]]*\](?:\([^()]*\)|\[[^\[\]]*\])?", "", text)
    text = _LINK.sub(r"[\1]" if keep_brackets else r"\1", text)
    text = _REF.sub(r"\2", text)
    return _URL.sub("", text).replace("](", "")


def _sanitize(text: str) -> str | None:
    text = text[:_INPUT]  # Khối nào cũng bị cắt về 4.000 ký tự, phần sau không bao giờ hiện ra.
    for _ in range(16):
        before = text
        text = _visible(html.unescape(unquote(text)))
        text = re.sub(r"<!--.*?(?:-->|$)", "", text, flags=re.S)
        text = _TAG.sub("", text)
        text = _OPEN_TAG.sub("", _links(text)).strip()
        if text == before:
            return text
    return None


def _secret(text: str) -> bool:
    raw = text.encode("utf-8", errors="replace")
    return mask_secrets(raw) != raw


def _text(block: Block) -> str:
    if isinstance(block, (Finding, Draft)):
        return block.text
    return block.title or "" if isinstance(block, Table) else ""


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 6] + " [cut]"


_FITS = {
    "requests": {"request"},
    "run": {"request", "stage_run", "attempt", "artifact"},
    "manager": {"incident", "evaluation", "decision", "system_figures"},
    "fleet": {"agent_version", "project_figures", "system_figures"},
    "registry": {"agent_version"},
    "cost": {"project_figures", "system_figures"},
    "accounts": set(),
    "audit": {"audit", "decision"},
}


def clean(
    raw: RawAnswer,
    refs: Mapping[str, Source],
    results: tuple[ToolResult, ...],
    *,
    allow_draft: bool,
) -> Answer:
    """Nguồn là tập đã kiểm của caller; chỉ số bảng bắt đầu từ 0."""
    candidates: list[Block] = []
    original = tuple(_text(b) for b in raw.blocks)
    for block in raw.blocks[:24]:
        if isinstance(block, Draft) and not allow_draft:
            continue
        if isinstance(block, Table) and block.result >= len(results):
            continue
        if isinstance(block, Open):
            source = refs.get(block.ref) if block.ref is not None else None
            candidates.append(
                block.model_copy(
                    update={
                        "ref": block.ref if source and source.kind in _FITS[block.screen] else None,
                    }
                )
            )
            continue
        text = _visible(_text(block)) if isinstance(block, Draft) else _sanitize(_text(block))
        if text is None:
            text = "[withheld: unstable]"
            if isinstance(block, Draft):
                block = block.model_copy(update={"reason": "unstable"})
        if isinstance(block, Finding):
            block = block.model_copy(update={"text": text, "refs": tuple(r for r in block.refs if r in refs)})
        elif isinstance(block, Draft):
            block = block.model_copy(update={"text": text})
        else:
            block = block.model_copy(update={"title": text or None})
        if text or isinstance(block, Table):
            candidates.append(block)
    texts = tuple(_text(b) for b in candidates)
    # Kiểm trước cắt và cả hai cách nối để bắt secret bị chia giữa các khối.
    secret = any(_secret(t) for t in (*original, *texts)) or any(
        _secret(sep.join(group)) for sep in ("", "\n") for group in (original, texts)
    )
    blocks: list[Block] = []
    for block in candidates:
        if isinstance(block, (Finding, Draft)):
            text = (
                "[withheld: secret]"
                if secret
                else _cut(block.text, 16000 if isinstance(block, Draft) else 4000)
            )
            update: dict[str, object] = {"text": text}
            if isinstance(block, Draft) and secret:
                update["reason"] = "secret"
            block = block.model_copy(update=update)
        elif isinstance(block, Table):
            block = block.model_copy(
                update={
                    "title": "[withheld: secret]"
                    if secret
                    else _cut(block.title, 4000)
                    if block.title
                    else None
                }
            )
        blocks.append(block)
    known = any(
        isinstance(b, Table)
        or isinstance(b, Finding)
        and bool(b.refs)
        or isinstance(b, Open)
        and b.ref is not None
        for b in blocks
    )
    sources = {s.sort_key(): s for s in refs.values()}
    for result in results:
        sources.update((s.sort_key(), s) for s in result.sources)
    return Answer(
        blocks=tuple(blocks),
        sources=tuple(sorted(sources.values())),
        no_source=not known,
    )


def _export_text(text: str) -> str:
    text = _visible(text).replace("\n", " ").replace("\t", " ")
    for _ in range(16):
        before = text
        text = _visible(_links(html.unescape(unquote(text)), keep_brackets=True))
        if text == before:
            break
    else:
        return "[withheld: unstable]"
    return text


def _escape(text: str) -> str:
    # Giữ chữ và dấu câu dưới dạng ký tự, không tạo cú pháp HTML/Markdown.
    text = _export_text(text)
    if _secret(text):
        return "[withheld: secret]"
    text = re.sub(r"([\\`*_{}\[\]()#+.!|~=$^-])", r"\\\1", text)
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def to_markdown(
    answer: Answer,
    results: tuple[ToolResult, ...],
    titles: tuple[str, str] = ("What the data shows", "Possible reasons, not certain"),
) -> str:
    """Xuất cùng cấu trúc sạch; số liệu chỉ lấy từ kết quả hàm."""
    sections: tuple[list[str], list[str]] = ([], [])
    for block in answer.blocks:
        target = sections[1 if isinstance(block, Finding) and block.kind == "maybe" else 0]
        if isinstance(block, (Finding, Draft)):
            target.append(_escape(block.text))
        elif isinstance(block, Table) and 0 <= block.result < len(results):
            result = results[block.result]
            if block.title:
                target.append(_escape(block.title))
            cells = (*result.columns, *(str(c) for row in result.rows for c in row if c is not None))
            cells = tuple(_export_text(c) for c in cells)
            if (
                _secret("".join(cells))
                or _secret("\n".join(cells))
                or any(
                    _secret("".join(_export_text(str(c)) for c in row if c is not None))
                    for row in result.rows
                )
            ):
                target.append("[withheld: secret]")
                continue
            table = [
                "| " + " | ".join(_escape(c) for c in result.columns) + " |",
                "| " + " | ".join("---" for _ in result.columns) + " |",
            ]
            table.extend(
                "| " + " | ".join(_escape(str(c)) if c is not None else "No data" for c in row) + " |"
                for row in result.rows
            )
            target.append("\n".join(table))
    return "\n\n".join(
        "## " + _escape(title) + "\n\n" + "\n\n".join(section)
        for title, section in zip(titles, sections, strict=True)
    )
