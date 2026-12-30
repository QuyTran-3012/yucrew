"""Bài học sau merge: `lessons.json` đã được nhận thành bản nháp tri thức của project.

`read_repository` đọc stack và rule ngoài giao dịch. `record` chạy trong giao dịch nhận stage nên
chỉ dùng phần của `catalog` được phép khi đang giữ request. Bài học là dữ liệu: không chạy, không là rule.
"""

import hashlib
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, Engine, Row, select

from aegisflow.context import agent_proposals
from aegisflow.context.projection import mask_secrets
from aegisflow.context.rules import RuleInvalid, find_conflicts
from aegisflow.context.source_tree import SourceRejected, SourceTree
from aegisflow.context.sources import SourceBundle, SourceItem, collect
from aegisflow.context.stack import detect_stack
from aegisflow.db import tables as t
from aegisflow.knowledge import catalog, publish
from aegisflow.knowledge.search import GLOBAL_TAG
from aegisflow.orchestration.schedule import after_merge

ANALYSER_VERSION = "1"  # Tăng khi đổi luật của file này.
MAX_LESSONS = 10
MAX_TEXT = 2000
MAX_TITLE = 80
_LESSON_PATH = "lesson-under-review"


@dataclass(frozen=True)
class Repository:
    stacks: tuple[str, ...] = ()
    rules: tuple[SourceItem, ...] = ()
    read: bool = False
    skills: frozenset[str] = frozenset()
    registry_roles: Mapping[str, str] = field(default_factory=dict)


def read_repository(
    engine: Engine,
    data_dir: Path,
    project_id: str,
    request_id: str,
    *,
    skills: frozenset[str] = frozenset(),
    registry_roles: Mapping[str, str] | None = None,
) -> Repository:
    """Đọc head đã merge; skill và vai trò do snapshot của request cung cấp."""
    roles = registry_roles or {}
    # Nạp muộn: stage_context nạp context.manifests, module này lại nạp orchestration.commit.
    from aegisflow.execution.stage_context import find_clone

    with engine.connect() as conn:
        clone = find_clone(conn, project_id, request_id, data_dir)
        head = conn.scalar(
            select(t.request.c.head_sha).where(
                t.request.c.project_id == project_id, t.request.c.id == request_id
            )
        )
    if clone is None or head is None:
        return Repository(skills=skills, registry_roles=roles)
    try:
        tree = SourceTree(clone, head)
        stack = detect_stack(tree)
        bundle = collect(tree, ("**",), "")
    except SourceRejected:
        return Repository(skills=skills, registry_roles=roles)
    names = {*stack.lang, *(f.name for f in stack.framework), *stack.ui, *stack.db, *stack.test}
    return Repository(
        tuple(sorted(names)), tuple(item for item in bundle.items if item.required), True, skills, roles
    )


def normalise(text: str) -> str:
    """Bỏ khác biệt về hoa thường, dấu, khoảng trắng, dấu câu và dạng Unicode."""
    text = unicodedata.normalize("NFKD", text.casefold()).casefold().replace("đ", "d")
    kept = (" " if unicodedata.category(c)[0] in "PZC" else c for c in text if not unicodedata.combining(c))
    return " ".join("".join(kept).split())


def _clean(text: str) -> str:
    text = text.encode("utf-8", "replace").decode("utf-8")
    # Bỏ ký tự điều khiển trước khi che, để chúng không tách một secret làm đôi.
    text = "".join(c for c in text if c in "\n\t" or unicodedata.category(c) != "Cc")
    return mask_secrets(text.encode()).decode("utf-8", "replace").strip()


def _title(body: str) -> str:
    """Dòng chữ đầu tiên, cắt ở ranh giới từ."""
    lines = (line.strip() for line in body.splitlines())
    first = next((line for line in lines if line and not line.startswith(("```", "~~~"))), body)
    line = " ".join(first.split())
    if len(line) <= MAX_TITLE:
        return line
    head = line[:MAX_TITLE]
    return (head.rsplit(" ", 1)[0] if " " in head else head) + "…"


def _contradiction(body: str, rules: tuple[SourceItem, ...]) -> str | None:
    """Lý do giữ bản khi bài học viết đúng dạng rule và trái một rule bắt buộc của repository."""
    lesson = SourceItem(
        path=_LESSON_PATH,
        start=1,
        end=max(1, len(body.splitlines())),
        sha256=hashlib.sha256(body.encode()).hexdigest(),
        reason="lesson",
        required=True,
        text=body,
    )
    for rule in rules:
        try:
            conflicts = find_conflicts(SourceBundle(sha="", items=(rule, lesson), skipped=()))
        except RuleInvalid:
            continue  # Không đúng dạng parser hiểu thì không đoán.
        for conflict in conflicts:
            paths = {place.path for place in conflict.sources}
            if _LESSON_PATH in paths and rule.path in paths:
                place = next(p for p in conflict.sources if p.path == rule.path)
                return f"rule_conflict: {conflict.key} {place.path}:{place.line}"[:500]
    return None


def _receipt(conn: Connection, request: Row) -> tuple[str, str] | None:
    """(merge SHA, người duyệt) theo receipt còn hiệu lực của merge `verified`."""
    if not after_merge(request):
        return None
    payload = conn.scalar(
        select(t.system_record.c.payload).where(
            t.system_record.c.project_id == request.project_id,
            t.system_record.c.request_id == request.id,
            t.system_record.c.id == request.merge["receipt"].get("record_id"),
            t.system_record.c.kind == "merge_receipt",
            t.system_record.c.payload["active"].astext == "true",
        )
    )
    return None if payload is None else (request.merge["sha"], payload["actor_id"])


def _existing(conn: Connection, project_id: str) -> dict[str, list[Row]]:
    version, source = catalog.version, catalog.source
    rows = conn.execute(
        select(version.c.id, version.c.body, version.c.status, version.c.hold_reason)
        .join(source, source.c.id == version.c.source_id)
        .where(source.c.project_id == project_id, source.c.kind == "lesson")
        .order_by(version.c.hold_reason.is_not(None), version.c.created_at, version.c.id)
    )
    found: dict[str, list[Row]] = {}
    for row in rows:
        found.setdefault(normalise(row.body), []).append(row)
    return found


def _candidates(content: Mapping[str, Any]) -> tuple[dict[str, tuple[str, bool]], int]:
    """{văn bản chuẩn hóa: (nội dung đã che, đề nghị global)} và số mục bị loại."""
    items: dict[str, tuple[str, bool]] = {}
    omitted = 0
    for lesson in content["lessons"]:
        body = _clean(lesson["text"])
        key = normalise(body)
        # Chỉ còn dấu câu hoặc dòng đã che thì không còn gì để học.
        if not normalise(body.replace("[line withheld]", "")) or len(body) > MAX_TEXT:
            omitted += 1
            continue
        wish = lesson["scope"] == "global"
        if key in items:
            items[key] = (items[key][0], items[key][1] or wish)
        elif len(items) < MAX_LESSONS:
            items[key] = (body, wish)
        else:
            omitted += 1
    return items, omitted


def record(
    conn: Connection,
    request: Row,
    artifact_id: str,
    content: Mapping[str, Any],
    repository: Repository,
) -> dict[str, int | bool] | None:
    """Số đếm cho event; None khi không có receipt `verified` hoặc lượt này đã học rồi."""
    receipt = _receipt(conn, request)
    if receipt is None:
        return None
    merge_sha, owner_id = receipt
    project_id = request.project_id
    try:
        catalog.start_learning(conn, project_id, request.id, merge_sha, ANALYSER_VERSION)
    except catalog.KnowledgeRefused:
        return None
    origin = catalog.LessonOrigin(
        project_id=project_id, request_id=request.id, merge_sha=merge_sha, artifact_id=artifact_id
    )
    items, omitted = _candidates(content)
    counts = {"proposed": 0, "repeated": 0, "held": 0, "revoked": 0, "omitted": omitted}
    found = _existing(conn, project_id)
    # Thứ tự khóa duy nhất cho mọi lượt: hai giao dịch cùng tạo nhiều bài không khóa chéo nhau.
    for key in sorted(items, key=lambda k: hashlib.sha256(k.encode()).hexdigest()):
        body, wish = items[key]
        reason = _contradiction(body, repository.rules)
        matches = found.get(key, [])
        draft = None
        if not matches or reason is not None and any(row.status != "revoked" for row in matches):
            # Khóa nguồn suy từ nội dung: hai request cùng lúc thì DB chỉ cho một bên tạo.
            name = "lesson-" + hashlib.sha256(key.encode()).hexdigest()
            new = catalog.NewSource(
                project_id=project_id,
                kind="lesson",
                owner_id=owner_id,
                stacks=repository.stacks,
                key=name if reason is None else f"{name}-{request.id}",
            )
            text = catalog.Content(title=_title(body), tags=(GLOBAL_TAG,) if wish else (), body=body)
            try:
                draft = catalog.create_source(conn, new, text, origin)
            except catalog.KnowledgeRefused as refused:
                if refused.code != "source_exists":
                    raise
                matches = _existing(conn, project_id).get(key, [])
        if draft is not None:
            counts["proposed"] += 1
            if reason is not None:
                publish.submit(
                    conn, project_id, draft.version_id, digest=draft.digest, revision=1, hold_reason=reason
                )
                counts["held"] += 1
            continue
        live = [row for row in matches if row.status != "revoked"]
        if not live:
            counts["revoked"] += bool(matches)
        else:
            try:
                if reason is None:
                    catalog.add_origin(conn, project_id, live[0].id, origin)
            except catalog.KnowledgeRefused as refused:
                if refused.code != "revoked":  # Vừa bị thu hồi sau lúc đọc.
                    raise
                counts["revoked"] += 1
            else:
                counts["repeated"] += 1
    return (
        counts
        | agent_proposals.collect(
            conn, request, artifact_id, content, repository.skills, repository.registry_roles
        )
        | {"repositoryRead": repository.read}
    )
