"""Chọn đoạn tri thức cho prompt của một lượt và ghim đúng các bản đã đưa.

Mỗi lần chọn đọc lại từ DB, không giữ bộ nhớ đệm. Không giữ giao dịch khi tìm hay soạn prompt.
"""

import logging
from collections.abc import Callable

from sqlalchemy import Engine

from aegisflow.context.compiler import PromptPacket, knowledge_tokens
from aegisflow.context.passages import KnowledgeReference, Passage
from aegisflow.contracts.artifacts import PlanTask, Stack
from aegisflow.knowledge.catalog import KnowledgeRefused
from aegisflow.knowledge.revoke import give
from aegisflow.knowledge.search import Query, search, searchable
from aegisflow.knowledge.served import ServedVersion, served
from aegisflow.orchestration.claim import Lease
from aegisflow.orchestration.commit import LeaseLost

log = logging.getLogger(__name__)
_LIMIT = 3
_CHOICES = 3  # lần đầu và tối đa hai lần chọn lại
_DESCRIPTION_CHARS = 1000  # mô tả dài làm loãng truy vấn
_SCOPED = "scoped"


def query_text(title: str, description: str | None, task: PlanTask | None) -> str:
    """Quy tắc cố định: yêu cầu rồi task, không qua model."""
    parts = [title, (description or "")[:_DESCRIPTION_CHARS]]
    if task is not None:
        parts += [task.title, task.goal]
    return "\n".join(part for part in parts if part)


def _stacks(stack: Stack) -> dict[str, str | None]:
    """Ngôn ngữ không có version trong context pack, nên nguồn giới hạn dải version sẽ không khớp."""
    return {name: None for name in stack.lang} | {item.name: item.version for item in stack.framework}


def _read(engine: Engine, project_id: str, stack: Stack) -> dict[str, ServedVersion]:
    found: dict[str, ServedVersion] = {}
    with engine.connect() as conn:
        for name, number in sorted(_stacks(stack).items()):
            for item in served(conn, project_id, name, number).versions:
                found[item.entry.id] = item
    return found


def _find(found: dict[str, ServedVersion], project_id: str, text: str) -> tuple[Passage, ...]:
    # `served` đã lọc stack và version; gộp các stack về một tên để điểm so được với nhau.
    # Bản chép dùng chung có cùng digest với bản của project: chỉ đưa một, là bản của project
    # (thu hồi vì quyền ở bản đó kéo theo cả bản chép).
    unique = {
        item.entry.digest: item
        for item in sorted(found.values(), key=lambda v: (v.entry.project_id is not None, v.entry.id))
    }
    entries = tuple(
        item.entry.model_copy(update={"stacks": (_SCOPED,), "version_range": None})
        for item in sorted(unique.values(), key=lambda v: v.entry.id)
    )
    query = Query(project_id=project_id, stack=_SCOPED, stack_version=None, text=text, limit=_LIMIT)
    # Trần token tính trên phần đã dựng ở `_fit`, không tính ở đây.
    hits = search(entries, query, max_tokens=2**62).hits
    return tuple(
        Passage(
            source_id=hit.id,
            version_id=found[hit.id].version_id,
            version=hit.version,
            digest=hit.digest,
            score=round(hit.score, 4),
            title=found[hit.id].entry.title,
            tags=searchable(found[hit.id].entry.tags),
            body=found[hit.id].entry.body,
        )
        for hit in hits
    )


def _fit(passages: tuple[Passage, ...], max_tokens: int) -> tuple[Passage, ...]:
    chosen: tuple[Passage, ...] = ()
    for item in passages:
        if knowledge_tokens((*chosen, item)) <= max_tokens:
            chosen = (*chosen, item)
    return chosen


def compile_with_knowledge(
    engine: Engine,
    lease: Lease,
    *,
    stack: Stack,
    text: str,
    max_tokens: int,
    compile: Callable[[tuple[Passage, ...]], PromptPacket],
) -> tuple[PromptPacket, tuple[KnowledgeReference, ...]]:
    refused: dict[str, KnowledgeReference] = {}  # theo version_id
    for _ in range(_CHOICES):
        found = {
            key: item
            for key, item in _read(engine, lease.project_id, stack).items()
            if item.version_id not in refused
        }
        candidates = _find(found, lease.project_id, text)
        fitting = _fit(candidates, max_tokens)
        packet = compile(fitting)
        given = tuple(item for item in fitting if item.part not in packet.dropped)
        if given:
            try:
                with engine.begin() as conn:
                    give(conn, lease, [(item.version_id, item.digest) for item in given])
            except KnowledgeRefused as error:
                if error.code == "lease_lost":
                    raise LeaseLost("lease_lost") from None
                log.info("knowledge_refused code=%s count=%d", error.code, len(given))
                live = {item.version_id for item in _read(engine, lease.project_id, stack).values()}
                gone = [item for item in given if item.version_id not in live] or given
                refused |= {item.version_id: item.reference(error.code) for item in gone}
                continue
        references = tuple(
            item.reference(
                None if item in given else "window" if item.part in packet.dropped else "token_limit"
            )
            for item in candidates
        )
        return packet, (*references, *refused.values())
    return compile(()), tuple(refused.values())
