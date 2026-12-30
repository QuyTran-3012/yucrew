from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from typing import Literal

from pydantic import Field

from aegisflow.context.compiler import estimate
from aegisflow.contracts.base import Contract


class Entry(Contract):
    id: str
    version: int
    project_id: str | None
    stacks: tuple[str, ...]
    version_range: tuple[str, str] | None
    tags: tuple[str, ...]
    title: str
    body: str
    digest: str
    state: Literal["approved", "revoked"]


class Query(Contract):
    project_id: str
    stack: str
    stack_version: str | None
    text: str
    limit: int = Field(ge=1, le=3)


class Hit(Contract):
    id: str
    version: int
    digest: str
    score: float
    matched_terms: tuple[str, ...]


class SearchResult(Contract):
    hits: tuple[Hit, ...]
    dropped: dict[str, int]
    reason: Literal["no_match"] | None
    tokens: int
    over_budget: tuple[str, ...] = ()


# Từ chức năng ít mang nội dung truy hồi, sau khi bỏ dấu.
_STOP = frozenset(
    """va la cua cho trong mot nhung cac voi khi duoc co the nay do nao gi
    the tu de tai den tren duoi o vao ra hay hoac neu thi ma bi da dang se
    khong chua roi cung lai toi chung minh no kia ay
    nhieu nhat dau sao nhu ve theo qua sau truoc giua con tung
    the a an and or of to in on at for from with by is are was were be been being
    this that these those it its as if then than but not no do does did has have had
    can could would should will may what which who how where when why all any some
    your you we our they their i me my them us there here into about also""".split()
)
# Phần tối thiểu của câu hỏi phải khớp, để câu dài không khớp nhờ một chi tiết phụ.
_MIN_COVERAGE = 0.15
# Giảm độ chênh do tần suất để từ hiếm không lấn át toàn câu.
_RARITY_WEIGHT = 0.25


# Thẻ có tiền tố này là ghi chú của hệ thống, không phải nội dung để tìm.
RESERVED_TAG = "aegis:"
GLOBAL_TAG = RESERVED_TAG + "scope-global"  # Bài học được đề nghị dùng chung.


def searchable(tags: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(tag for tag in tags if not tag.startswith(RESERVED_TAG))


def _terms(text: str) -> list[str]:
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", text)
    text = unicodedata.normalize("NFD", text.lower().replace("đ", "d"))
    text = "".join(c for c in text if not unicodedata.combining(c))
    terms = []
    for chunk in re.findall(r"[\w./]+", text, re.UNICODE):
        parts = re.findall(r"[^\W_]+", chunk, re.UNICODE)
        whole = "".join(parts)
        terms.extend(part for part in parts if part not in _STOP)
        if len(parts) > 1 and whole not in _STOP:
            terms.append(whole)
    return terms


def _features(text: str) -> list[str]:
    words = _terms(text)
    pairs = []
    previous = None
    for chunk in re.findall(r"[\w./]+", text, re.UNICODE):
        parts = _terms(chunk)
        if not parts:
            previous = None
            continue
        if previous:
            pairs.append(f"{previous} {parts[0]}")
        pairs.extend(f"{a} {b}" for a, b in zip(parts, parts[1:], strict=False))
        previous = parts[-1]
    return words + pairs


def _version(value: str) -> tuple[int, ...]:
    parts = value.split(".")
    if not parts or any(not part.isdigit() for part in parts):
        return ()
    return tuple(int(part) for part in parts)


def in_scope(entry: Entry, query: Query) -> str | None:
    if entry.project_id not in (None, query.project_id):
        return "private"
    if query.stack not in entry.stacks:
        return "stack"
    if entry.state != "approved":
        return "revoked"
    if entry.version_range:
        if query.stack_version is None:
            return "version_unknown"
        value, low, high = map(_version, (query.stack_version, *entry.version_range))
        size = max(len(value), len(low), len(high))
        value = value + (0,) * (size - len(value))
        low = low + (0,) * (size - len(low))
        high = high + (float("inf"),) * (size - len(high))
        if (
            not _version(query.stack_version)
            or not _version(entry.version_range[0])
            or not _version(entry.version_range[1])
            or not low <= value <= high
        ):
            return "version"
    return None


def search(entries: tuple[Entry, ...], query: Query, *, max_tokens: int) -> SearchResult:
    dropped: Counter[str] = Counter()
    scoped = []
    for entry in entries:
        reason = in_scope(entry, query)
        if reason == "private":
            continue
        if reason:
            dropped[reason] += 1
        else:
            scoped.append(entry)
    result = rank(tuple(scoped), query.text, limit=query.limit, max_tokens=max_tokens)
    dropped.update(result.dropped)
    return result.model_copy(update={"dropped": dict(dropped)})


def rank(entries: tuple[Entry, ...], text: str, *, limit: int, max_tokens: int) -> SearchResult:
    dropped: Counter[str] = Counter()
    scoped = entries
    docs = [
        Counter(_features(e.title) * 3 + _features(" ".join(searchable(e.tags))) * 2 + _features(e.body))
        for e in scoped
    ]
    lengths = [sum(doc.values()) for doc in docs]
    avg = sum(lengths) / len(lengths) if lengths else 0
    terms = set(_terms(text))
    pairs = set(_features(text)) - terms
    df = Counter(term for doc in docs for term in doc)
    weights = {t: 1 + math.log((len(docs) + 1) / (df[t] + 1)) * _RARITY_WEIGHT for t in terms}
    total_weight = sum(weights.values())
    ranked = []
    for entry, doc, length in zip(scoped, docs, lengths, strict=True):
        matched = sorted(terms & doc.keys())
        if not matched:
            continue
        # Âm tiết rời như "trình" hay "bản" có ở mọi mục: cần một từ ghép, một thẻ, hoặc khớp cả câu.
        specific = (
            pairs & doc.keys()
            or terms & set(_terms(" ".join(searchable(entry.tags))))
            or len(matched) == len(terms)
        )
        if not specific or sum(weights[t] for t in matched) < _MIN_COVERAGE * total_weight:
            dropped["weak"] += 1
            continue
        score = sum(
            math.log(1 + (len(docs) - df[t] + 0.5) / (df[t] + 0.5))
            * doc[t]
            * 2.2
            / (doc[t] + 1.2 * (0.25 + 0.75 * length / avg))
            for t in (*matched, *sorted(pairs & doc.keys()))
        )
        ranked.append((entry, score, tuple(matched)))
    ranked.sort(key=lambda item: (-item[1], item[0].id))
    hits = []
    used = 0
    over_budget = []
    for entry, score, matched in ranked:
        if len(hits) == limit:
            break
        cost = estimate(entry.title + "\n" + " ".join(searchable(entry.tags)) + "\n" + entry.body)
        if used + cost > max_tokens:
            over_budget.append(entry.id)
            dropped["budget"] += 1
            continue
        used += cost
        hits.append(
            Hit(id=entry.id, version=entry.version, digest=entry.digest, score=score, matched_terms=matched)
        )
    return SearchResult(
        hits=tuple(hits),
        dropped=dict(dropped),
        reason=None if hits else "no_match",
        tokens=used,
        over_budget=tuple(over_budget),
    )
