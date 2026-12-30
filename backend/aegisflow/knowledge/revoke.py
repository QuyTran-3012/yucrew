"""Thu hồi tri thức và ghi version đã đưa cho một lượt chạy. Thứ tự khóa nằm ở `catalog`.

`rights`: mất quyền dùng nội dung, nên lượt đang giữ bản đó bị `fence` từ chối kết quả.
`outdated`: nội dung cũ, lượt đang chạy giữ bản đã ghim.
`rights` kéo theo mọi nguồn dùng chung đã chép từ nội dung bị thu hồi.
"""

from collections.abc import Sequence
from datetime import datetime
from itertools import groupby
from typing import Literal

from sqlalchemy import Connection, Row, exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from aegisflow.api.decisions import change
from aegisflow.db import tables as t
from aegisflow.knowledge.catalog import (
    KnowledgeRefused,
    lock_source,
    lock_version,
    source,
    version,
)
from aegisflow.knowledge.publish import decide, require_owner
from aegisflow.orchestration.claim import Lease, fence, withdraw

type Reason = Literal["rights", "outdated"]


def _raise_epochs(conn: Connection, project_id: str | None, version_ids: Sequence[str]) -> None:
    """Mọi lần đưa bản cho lượt chạy đều khóa nguồn trước, nên tập này không lớn thêm sau khi khóa."""
    use, attempt = t.knowledge_use, t.attempt
    rows = conn.execute(
        select(attempt.c.project_id, attempt.c.request_id, attempt.c.id)
        .join(use, (use.c.project_id == attempt.c.project_id) & (use.c.attempt_id == attempt.c.id))
        .where(use.c.version_id.in_(version_ids), attempt.c.ended_at.is_(None))
        .distinct()
        .order_by(attempt.c.project_id, attempt.c.request_id, attempt.c.id)
    ).all()
    projects = {row.project_id for row in rows} | ({project_id} if project_id is not None else set())
    for affected in sorted(projects):
        conn.execute(
            update(t.project)
            .where(t.project.c.id == affected)
            .values(knowledge_epoch=t.project.c.knowledge_epoch + 1)
        )
    for (owner, request_id), group in groupby(rows, key=lambda row: (row.project_id, row.request_id)):
        withdraw(conn, owner, request_id, [row.id for row in group])


def _copies(conn: Connection, source_id: str, version_id: str | None) -> set[str]:
    """Nguồn dùng chung chép từ nguồn này (hoặc từ một version), kể cả bản chép của bản chép."""
    column = version.c.source_id == source_id if version_id is None else version.c.id == version_id
    parents = select(version.c.id).where(column)
    found: set[str] = set()
    while True:
        fresh = set(
            conn.scalars(
                select(source.c.id)
                .join(version, version.c.source_id == source.c.id)
                .where(
                    source.c.kind == "promoted",
                    source.c.id.not_in([source_id, *found]),
                    version.c.parent_id.in_(parents),
                )
            )
        )
        if not fresh:
            return found
        found |= fresh
        parents = select(version.c.id).where(version.c.source_id.in_(fresh))


def lock_family(
    conn: Connection,
    project_id: str | None,
    source_id: str,
    *,
    reason: Reason,
    version_id: str | None = None,
) -> list[Row]:
    """Khóa nguồn (và với `rights` là mọi bản chép) theo id tăng dần; trả các hàng bản chép.

    Gọi trước mọi khóa tri thức khác. `share` cũng khóa nguồn cha, nên khi tập đã khóa đủ thì không
    thể sinh thêm bản chép.
    """
    in_scope = source.c.project_id.is_not_distinct_from(project_id)
    if conn.scalar(select(source.c.id).where(source.c.id == source_id, in_scope)) is None:
        raise KnowledgeRefused("missing")
    while True:
        wanted = _copies(conn, source_id, version_id) if reason == "rights" else set()
        savepoint = conn.begin_nested()
        rows = {
            item: lock_source(conn, project_id if item == source_id else None, item)
            for item in sorted(wanted | {source_id})
        }
        if reason != "rights" or _copies(conn, source_id, version_id) <= wanted:
            savepoint.commit()
            return [row for item, row in rows.items() if item != source_id]
        savepoint.rollback()  # có bản chép vừa commit: nhả khóa rồi khóa lại đúng thứ tự


def _close(conn: Connection, owner: Row, reason: Reason, actor_id: str) -> list[str]:
    """Thu hồi một nguồn đã khóa cùng mọi version; trả id các version của nó."""
    rows = conn.execute(
        select(version)
        .where(version.c.source_id == owner.id)
        .order_by(version.c.id)
        .with_for_update(key_share=True)
    ).all()
    change(
        conn,
        source,
        owner,
        served_version_id=None,
        revoked_at=func.clock_timestamp(),
        revoked_reason=reason,
        revoked_by=actor_id,
    )
    for row in rows:
        if row.status != "revoked":
            change(conn, version, row, status="revoked")
        if row.status != "revoked" or reason == "rights":
            decide(conn, row, actor_id, "revoke", revoke_reason=reason)
    return [row.id for row in rows]


def _close_copies(conn: Connection, copies: Sequence[Row], actor_id: str) -> list[str]:
    """Bản chép đã thu hồi vì quyền thì đã xử lý xong từ lần đó."""
    return [
        version_id
        for owner in copies
        if owner.revoked_reason != "rights"
        for version_id in _close(conn, owner, "rights", actor_id)
    ]


def revoke_version(
    conn: Connection, project_id: str | None, version_id: str, *, reason: Reason, actor_id: str
) -> None:
    """Có hiệu lực ngay ở mọi trạng thái. Bản đã thu hồi vì lỗi thời vẫn nâng được thành `rights`."""
    require_owner(conn, actor_id)
    source_id = conn.scalar(select(version.c.source_id).where(version.c.id == version_id))
    if source_id is None:
        raise KnowledgeRefused("missing")
    copies = lock_family(conn, project_id, source_id, reason=reason, version_id=version_id)
    owner, row = lock_version(conn, project_id, version_id)
    if row.status == "revoked":
        decision = t.knowledge_decision
        by_right = exists().where(
            decision.c.version_id == row.id,
            decision.c.digest == row.digest,
            decision.c.revoke_reason == "rights",
        )
        if reason != "rights" or conn.scalar(select(by_right)):
            raise KnowledgeRefused("revoked")
    else:
        if owner.served_version_id == row.id:
            change(conn, source, owner, served_version_id=None)
        change(conn, version, row, status="revoked")
    decide(conn, row, actor_id, "revoke", revoke_reason=reason)
    if reason == "rights":
        _raise_epochs(conn, project_id, [row.id, *_close_copies(conn, copies, actor_id)])


def revoke_source(
    conn: Connection, project_id: str | None, source_id: str, *, reason: Reason, actor_id: str
) -> None:
    """Thu hồi nguồn cùng mọi version của nó."""
    require_owner(conn, actor_id)
    copies = lock_family(conn, project_id, source_id, reason=reason)
    owner = lock_source(conn, project_id, source_id)
    if owner.revoked_at is not None and (reason != "rights" or owner.revoked_reason == "rights"):
        raise KnowledgeRefused("revoked")
    ids = _close(conn, owner, reason, actor_id)
    if reason == "rights":
        _raise_epochs(conn, project_id, [*ids, *_close_copies(conn, copies, actor_id)])


def give(
    conn: Connection, lease: Lease, versions: Sequence[tuple[str, str]], *, now: datetime | None = None
) -> None:
    """Ghi (version, digest) mà lượt này nhận. Gọi khi giao dịch chưa khóa request.

    Khóa nguồn trước rồi mới `fence`: thu hồi xảy ra trước thì ở đây bị từ chối, xảy ra sau thì
    thấy hàng vừa ghi.
    """
    ids = sorted({version_id for version_id, _ in versions})
    visible = (
        select(version.c.id, version.c.digest, version.c.status, source.c.revoked_at)
        .join(source, source.c.id == version.c.source_id)
        .where(
            version.c.id.in_(ids),
            or_(source.c.project_id.is_(None), source.c.project_id == lease.project_id),
        )
    )
    conn.execute(
        select(source.c.id)
        .where(
            source.c.id.in_(select(version.c.source_id).where(version.c.id.in_(ids))),
            or_(source.c.project_id.is_(None), source.c.project_id == lease.project_id),
        )
        .order_by(source.c.id)
        .with_for_update(read=True)
    ).all()
    found = {row.id: row for row in conn.execute(visible)}
    if set(found) != set(ids):
        raise KnowledgeRefused("missing")
    if any(row.status == "revoked" or row.revoked_at is not None for row in found.values()):
        raise KnowledgeRefused("revoked")
    if any(row.status != "published" for row in found.values()):
        raise KnowledgeRefused("missing")
    if any(found[version_id].digest != digest for version_id, digest in versions):
        raise KnowledgeRefused("stale_digest")
    if fence(conn, lease, now=now) is None:
        raise KnowledgeRefused("lease_lost")
    for version_id in ids:
        conn.execute(
            insert(t.knowledge_use)
            .values(
                project_id=lease.project_id,
                attempt_id=lease.attempt_id,
                version_id=version_id,
                digest=found[version_id].digest,
            )
            .on_conflict_do_nothing()
        )
