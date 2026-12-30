"""Vòng đời của tri thức: tạo nguồn, bản nháp, nguồn gốc. Duyệt và xuất bản ở `publish`, thu hồi ở `revoke`.

Mọi hàm chạy trong giao dịch của bên gọi. `project_id` là phạm vi của nguồn: None là nguồn dùng chung.
Nguồn ngoài phạm vi trả "missing" như nguồn không tồn tại.

Thứ tự khóa: ... quỹ → knowledge_source (theo id) → knowledge_version → project → request → ...
Lệnh vòng đời dùng FOR NO KEY UPDATE, nên thêm nguồn gốc (khóa ngoại) khi đang giữ request không phải chờ.
"""

import hashlib
from collections.abc import Callable
from typing import Any, Literal
from uuid import uuid4

from sqlalchemy import Connection, Row, insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from aegisflow.contracts.base import Contract, GitSha, Id, Sha256, Text, canonical_json
from aegisflow.db import tables as t

source, version = t.knowledge_source, t.knowledge_version

type Code = Literal[
    "missing",
    "revoked",
    "stale_digest",
    "stale_revision",
    "not_draft",
    "not_pending",
    "not_approved",
    "not_owner",
    "not_measured",
    "evaluation_not_passed",
    "index_failed",
    "source_exists",
    "version_exists",
    "lesson_not_shareable",
    "already_shared",
    "already_learned",
    "lease_lost",
]


class KnowledgeRefused(ValueError):
    """Chỉ mang mã; bị từ chối nghĩa là hàm chưa ghi gì."""

    def __init__(self, code: Code) -> None:
        super().__init__(code)
        self.code: Code = code


class Content(Contract):
    title: Text
    tags: tuple[Text, ...] = ()
    body: Text

    @property
    def digest(self) -> str:
        return hashlib.sha256(canonical_json([self.title, list(self.tags), self.body])).hexdigest()


class CorpusFile(Contract):
    path: Text


class LessonOrigin(Contract):
    project_id: Id
    request_id: Id
    merge_sha: GitSha
    artifact_id: Id


type Origin = CorpusFile | LessonOrigin


class NewSource(Contract):
    project_id: Id | None
    kind: Literal["corpus", "lesson"]
    owner_id: Id
    stacks: tuple[Text, ...]
    version_range: tuple[Text, Text] | None = None
    key: Id | None = None  # None: tự sinh, dùng cho nguồn không có tên ngoài


class Draft(Contract):
    source_id: Id
    version_id: Id
    number: int
    digest: Sha256


# Nhận bản sắp phục vụ trong cùng giao dịch; ném lỗi thì con trỏ cũ đứng yên.
type Index = Callable[[Connection, Row[Any]], None]


def lock_source(conn: Connection, project_id: str | None, source_id: str) -> Row[Any]:
    row = conn.execute(
        select(source)
        .where(source.c.id == source_id, source.c.project_id.is_not_distinct_from(project_id))
        .with_for_update(key_share=True)
    ).first()
    if row is None:
        raise KnowledgeRefused("missing")
    return row


def lock_version(
    conn: Connection, project_id: str | None, version_id: str, digest: str | None = None
) -> tuple[Row[Any], Row[Any]]:
    """Khóa nguồn rồi version; đọc version sau khi có khóa nguồn nên luôn thấy trạng thái mới nhất."""
    source_id = conn.scalar(select(version.c.source_id).where(version.c.id == version_id))
    if source_id is None:
        raise KnowledgeRefused("missing")
    owner = lock_source(conn, project_id, source_id)
    row = conn.execute(
        select(version).where(version.c.id == version_id).with_for_update(key_share=True)
    ).one()
    if digest is not None and row.digest != digest:
        raise KnowledgeRefused("stale_digest")
    return owner, row


def _check_origin(conn: Connection, project_id: str | None, origin: Origin) -> None:
    if isinstance(origin, CorpusFile):
        return
    found = conn.scalar(
        select(t.artifact.c.id).where(
            t.artifact.c.project_id == project_id,
            t.artifact.c.project_id == origin.project_id,
            t.artifact.c.request_id == origin.request_id,
            t.artifact.c.id == origin.artifact_id,
        )
    )
    if found is None:
        raise KnowledgeRefused("missing")


def add_version(
    conn: Connection, source_id: str, number: int, parent_id: str | None, content: Content
) -> Draft:
    draft = Draft(source_id=source_id, version_id=uuid4().hex, number=number, digest=content.digest)
    conn.execute(
        insert(version).values(
            id=draft.version_id,
            source_id=source_id,
            number=number,
            parent_id=parent_id,
            title=content.title,
            tags=list(content.tags),
            body=content.body,
            digest=content.digest,
        )
    )
    return draft


def _save_origin(conn: Connection, version_id: str, origin: Origin) -> None:
    conn.execute(
        pg_insert(t.knowledge_origin)
        .values(version_id=version_id, **origin.model_dump())
        .on_conflict_do_nothing(constraint="uq_knowledge_origin_merge")
    )


def create_source(
    conn: Connection, new: NewSource, content: Content, origin: Origin, *, number: int = 1
) -> Draft:
    """Nguồn mới luôn có sẵn một bản nháp. Bài học luôn thuộc một project."""
    if new.kind == "lesson" and new.project_id is None:
        raise KnowledgeRefused("lesson_not_shareable")
    if new.project_id is not None and not conn.scalar(
        select(t.project.c.id).where(t.project.c.id == new.project_id)
    ):
        raise KnowledgeRefused("missing")
    _check_origin(conn, new.project_id, origin)
    low, high = new.version_range or (None, None)
    source_id = uuid4().hex
    created = conn.scalar(
        pg_insert(source)
        .values(
            id=source_id,
            project_id=new.project_id,
            key=new.key or source_id,
            kind=new.kind,
            owner_id=new.owner_id,
            stacks=list(new.stacks),
            version_low=low,
            version_high=high,
        )
        .on_conflict_do_nothing()
        .returning(source.c.id)
    )
    if created is None:
        raise KnowledgeRefused("source_exists")
    draft = add_version(conn, source_id, number, None, content)
    _save_origin(conn, draft.version_id, origin)
    return draft


def create_draft(
    conn: Connection,
    project_id: str | None,
    source_id: str,
    content: Content,
    origin: Origin,
    *,
    number: int | None = None,
) -> Draft:
    """Bản nháp kế tiếp; version cha là bản có số lớn nhất. Khóa nguồn: không gọi khi đang giữ request."""
    if lock_source(conn, project_id, source_id).revoked_at is not None:
        raise KnowledgeRefused("revoked")
    _check_origin(conn, project_id, origin)
    parent = conn.execute(
        select(version.c.id, version.c.number)
        .where(version.c.source_id == source_id)
        .order_by(version.c.number.desc())
        .limit(1)
    ).one()
    if number is not None and number <= parent.number:
        raise KnowledgeRefused("version_exists")
    draft = add_version(conn, source_id, number or parent.number + 1, parent.id, content)
    _save_origin(conn, draft.version_id, origin)
    return draft


def add_origin(conn: Connection, project_id: str, version_id: str, origin: LessonOrigin) -> None:
    """Bài học lặp lại chỉ thêm nguồn gốc; gọi lại không đổi gì. Không khóa hàng tri thức."""
    found = conn.execute(
        select(version.c.status, source.c.kind)
        .join(source, source.c.id == version.c.source_id)
        .where(version.c.id == version_id, source.c.project_id == project_id)
    ).first()
    if found is None or found.kind != "lesson":
        raise KnowledgeRefused("missing")
    if found.status == "revoked":
        raise KnowledgeRefused("revoked")
    _check_origin(conn, project_id, origin)
    _save_origin(conn, version_id, origin)


def start_learning(
    conn: Connection, project_id: str, request_id: str, merge_sha: str, analyser_version: str
) -> None:
    """Giữ khóa chống lặp của một lượt phân tích sau merge."""
    created = conn.scalar(
        pg_insert(t.knowledge_learn_run)
        .values(
            project_id=project_id,
            request_id=request_id,
            merge_sha=merge_sha,
            analyser_version=analyser_version,
        )
        .on_conflict_do_nothing()
        .returning(t.knowledge_learn_run.c.request_id)
    )
    if created is None:
        raise KnowledgeRefused("already_learned")
