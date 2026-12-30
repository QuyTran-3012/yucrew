"""Đọc tri thức đang phục vụ cho một project và stack. Chỉ đọc, không khóa hàng."""

from sqlalchemy import Connection, Select, or_, select

from aegisflow.contracts.base import Contract, Id
from aegisflow.db import tables as t
from aegisflow.knowledge.catalog import KnowledgeRefused, source, version
from aegisflow.knowledge.search import Entry, Query, in_scope


class ServedVersion(Contract):
    version_id: Id
    entry: Entry  # `entry.id` là mã nguồn


class Served(Contract):
    """Có thể giữ trong bộ nhớ đệm, nhưng phải qua `still_served` trước khi dùng lại."""

    project_id: Id
    epoch: int
    versions: tuple[ServedVersion, ...]


def _epoch(conn: Connection, project_id: str) -> int:
    epoch = conn.scalar(select(t.project.c.knowledge_epoch).where(t.project.c.id == project_id))
    if epoch is None:
        raise KnowledgeRefused("missing")
    return epoch


def _live(project_id: str) -> Select:
    """Con trỏ và trạng thái đều phải khớp; chỉ nguồn của project này và nguồn dùng chung."""
    return (
        select(
            version,
            source.c.project_id,
            source.c.stacks,
            source.c.version_low,
            source.c.version_high,
        )
        .join(source, (source.c.id == version.c.source_id) & (source.c.served_version_id == version.c.id))
        .where(
            or_(source.c.project_id.is_(None), source.c.project_id == project_id),
            source.c.revoked_at.is_(None),
            version.c.status == "published",
        )
    )


def served(conn: Connection, project_id: str, stack: str, stack_version: str | None) -> Served:
    # Đọc epoch trước: thu hồi chen giữa hai lệnh chỉ làm bản này bị từ chối ở lần kiểm sau.
    epoch = _epoch(conn, project_id)
    query = Query(project_id=project_id, stack=stack, stack_version=stack_version, text="", limit=3)
    versions = []
    for row in conn.execute(_live(project_id).where(source.c.stacks.contains([stack])).order_by(source.c.id)):
        entry = Entry(
            id=row.source_id,
            version=row.number,
            project_id=row.project_id,
            stacks=tuple(row.stacks),
            version_range=(row.version_low, row.version_high) if row.version_low is not None else None,
            tags=tuple(row.tags),
            title=row.title,
            body=row.body,
            digest=row.digest,
            state="approved",
        )
        if in_scope(entry, query) is None:
            versions.append(ServedVersion(version_id=row.id, entry=entry))
    return Served(project_id=project_id, epoch=epoch, versions=tuple(versions))


def still_served(conn: Connection, project_id: str, cached: Served) -> tuple[ServedVersion, ...]:
    """Phần của bản đã đệm còn dùng được theo DB. Epoch đã đổi hoặc khác project thì không trả gì."""
    if cached.project_id != project_id or _epoch(conn, project_id) != cached.epoch:
        return ()
    ids = [item.version_id for item in cached.versions]
    live = {row.id: row.digest for row in conn.execute(_live(project_id).where(version.c.id.in_(ids)))}
    return tuple(item for item in cached.versions if live.get(item.version_id) == item.entry.digest)


def served_digests(conn: Connection, ids: tuple[str, ...]) -> dict[str, tuple[str | None, str]]:
    """Các phiên bản còn phục vụ, kèm project và digest hiện tại."""
    rows = conn.execute(
        select(version.c.id, source.c.project_id, version.c.digest)
        .join(source, (source.c.id == version.c.source_id) & (source.c.served_version_id == version.c.id))
        .where(version.c.id.in_(ids), source.c.revoked_at.is_(None), version.c.status == "published")
    )
    return {row.id: (row.project_id, row.digest) for row in rows}
