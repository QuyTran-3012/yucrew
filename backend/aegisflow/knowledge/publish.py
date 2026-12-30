"""Gửi duyệt, duyệt, xuất bản và đổi sang dùng chung; cùng quy ước khóa và mã từ chối với `catalog`."""

from typing import Any
from uuid import uuid4

from sqlalchemy import Connection, Row, insert, or_, select
from sqlalchemy.dialects.postgresql import distinct_on

from aegisflow.api.decisions import change
from aegisflow.db import tables as t
from aegisflow.knowledge.catalog import (
    Code,
    Content,
    Draft,
    Index,
    KnowledgeRefused,
    add_version,
    lock_version,
    source,
    version,
)


def require_owner(conn: Connection, actor_id: str) -> None:
    if conn.scalar(select(t.actor.c.kind).where(t.actor.c.id == actor_id)) != "owner":
        raise KnowledgeRefused("not_owner")


def _step(
    conn: Connection,
    project_id: str | None,
    version_id: str,
    digest: str,
    revision: int,
    status: str,
    otherwise: Code,
) -> tuple[Row[Any], Row[Any]]:
    owner, row = lock_version(conn, project_id, version_id, digest)
    if owner.revoked_at is not None or row.status == "revoked":
        raise KnowledgeRefused("revoked")
    if row.revision != revision:
        raise KnowledgeRefused("stale_revision")
    if row.status != status:
        raise KnowledgeRefused(otherwise)
    return owner, row


def submit(
    conn: Connection,
    project_id: str | None,
    version_id: str,
    *,
    digest: str,
    revision: int,
    hold_reason: str | None = None,
) -> None:
    _, row = _step(conn, project_id, version_id, digest, revision, "draft", "not_draft")
    change(conn, version, row, status="pending", hold_reason=hold_reason)


def decide(conn: Connection, row: Row[Any], actor_id: str, action: str, **values: object) -> None:
    """Ghi quyết định trên đúng digest và revision đã xem."""
    conn.execute(
        insert(t.knowledge_decision).values(
            version_id=row.id,
            digest=row.digest,
            revision=row.revision,
            action=action,
            actor_id=actor_id,
            **values,
        )
    )


def approve(
    conn: Connection, project_id: str | None, version_id: str, *, digest: str, revision: int, actor_id: str
) -> None:
    require_owner(conn, actor_id)
    _, row = _step(conn, project_id, version_id, digest, revision, "pending", "not_pending")
    change(conn, version, row, status="approved")
    decide(conn, row, actor_id, "approve")


def _measurement(conn: Connection, project_id: str | None, digest: str) -> str | None:
    """Lượt eval mới nhất của đúng digest; None khi chưa đo.

    Lượt của project khác không được tính: kết quả của nó sẽ lộ rằng project đó có cùng nội dung.
    """
    run = t.evaluation_run
    keys = (run.c.case_id, run.c.case_version, run.c.evidence_kind)
    latest = (
        select(run)
        .ext(distinct_on(*keys))
        .where(
            run.c.subject_version == digest,
            or_(run.c.project_id.is_(None), run.c.project_id == project_id),
        )
        .order_by(*keys, run.c.recorded_at.desc(), run.c.seq.desc())
    )
    rows = conn.execute(latest).all()
    if any(row.verdict != "passed" for row in rows):
        raise KnowledgeRefused("evaluation_not_passed")
    return max(rows, key=lambda row: (row.recorded_at, row.seq)).id if rows else None


def publish(
    conn: Connection,
    project_id: str | None,
    version_id: str,
    *,
    digest: str,
    revision: int,
    source_revision: int,
    actor_id: str,
    index: Index,
    accept_unmeasured: bool = False,
) -> None:
    """Đổi trạng thái, con trỏ và chỉ mục cùng nhau. `source_revision` cho đúng một bản thắng khi đua."""
    require_owner(conn, actor_id)
    owner, row = _step(conn, project_id, version_id, digest, revision, "approved", "not_approved")
    if owner.revision != source_revision:
        raise KnowledgeRefused("stale_revision")
    measured = _measurement(conn, project_id, digest)
    if measured is None and not accept_unmeasured:
        raise KnowledgeRefused("not_measured")
    try:
        # Savepoint: bên gọi có commit sau khi bắt lỗi thì bản cũ vẫn phục vụ.
        with conn.begin_nested():
            change(conn, version, row, status="published")
            change(conn, source, owner, served_version_id=row.id)
            decide(
                conn,
                row,
                actor_id,
                "publish",
                evaluation_run_id=measured,
                accepted_unmeasured=measured is None,
            )
            _build(index, conn, row)
    except _IndexFailed:
        raise KnowledgeRefused("index_failed") from None


class _IndexFailed(Exception):
    pass


def _build(index: Index, conn: Connection, row: Row[Any]) -> None:
    try:
        index(conn, row)
    except Exception:
        # Lỗi gốc có thể chứa nội dung bài.
        raise _IndexFailed from None


def share(
    conn: Connection, project_id: str, version_id: str, *, digest: str, revision: int, actor_id: str
) -> Draft:
    """Chủ dự án đưa bản của một project sang nguồn dùng chung mới; bản mới là nháp, phải duyệt lại."""
    require_owner(conn, actor_id)
    owner, row = lock_version(conn, project_id, version_id, digest)
    if owner.revoked_at is not None or row.status == "revoked":
        raise KnowledgeRefused("revoked")
    if row.revision != revision:
        raise KnowledgeRefused("stale_revision")
    copies = (
        select(version.c.id)
        .join(source, source.c.id == version.c.source_id)
        .where(version.c.parent_id == row.id, source.c.kind == "promoted", version.c.status != "revoked")
    )
    if conn.scalar(copies.limit(1)) is not None:
        raise KnowledgeRefused("already_shared")
    source_id = uuid4().hex
    conn.execute(
        insert(source).values(
            id=source_id,
            project_id=None,
            key=source_id,
            kind="promoted",
            owner_id=actor_id,
            stacks=owner.stacks,
            version_low=owner.version_low,
            version_high=owner.version_high,
        )
    )
    content = Content(title=row.title, tags=tuple(row.tags), body=row.body)
    draft = add_version(conn, source_id, 1, row.id, content)
    origin = t.knowledge_origin
    fields = ("path", "project_id", "request_id", "merge_sha", "artifact_id")
    conn.execute(
        insert(origin).from_select(
            ["version_id", *fields],
            select(version.c.id, *(origin.c[name] for name in fields))
            .select_from(origin.join(version, version.c.id == draft.version_id))
            .where(origin.c.version_id == row.id)
            .order_by(origin.c.seq),
        )
    )
    return draft
