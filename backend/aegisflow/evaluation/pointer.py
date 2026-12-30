"""Con trỏ version đang dùng: lịch sử chỉ thêm, hàng mới nhất là hàng có hiệu lực."""

from typing import Any, Literal

from sqlalchemy import Connection, Row, select, text
from sqlalchemy.dialects.postgresql import insert

from aegisflow.db.tables import evaluation_version as pointer

SCOPE = "global"


def latest(conn: Connection) -> Row[Any] | None:
    return conn.execute(
        select(pointer).where(pointer.c.scope == SCOPE).order_by(pointer.c.revision.desc()).limit(1)
    ).first()


def active_version(conn: Connection) -> str | None:
    """None khi chưa có version nào được chọn: worker dùng bản đã cài."""
    row = latest(conn)
    return row.subject_version if row else None


def last_active(conn: Connection, version: str) -> Row[Any] | None:
    return conn.execute(
        select(pointer)
        .where(pointer.c.scope == SCOPE, pointer.c.subject_version == version)
        .order_by(pointer.c.revision.desc())
        .limit(1)
    ).first()


def append(
    conn: Connection, *, after: int, action: Literal["activate", "rollback"], **values: Any
) -> int | None:
    """Ghi revision kế tiếp; None khi giao dịch khác đã ghi trước."""
    return conn.scalar(
        insert(pointer)
        .values(scope=SCOPE, revision=after + 1, action=action, **values)
        .on_conflict_do_nothing(index_elements=["scope", "revision"])
        .returning(pointer.c.revision)
    )


def lock_latest(conn: Connection) -> Row[Any] | None:
    """Khóa cả trường hợp chưa có hàng; luôn đọc lại sau khi đợi."""
    conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": 485901232})
    return conn.execute(
        select(pointer)
        .where(pointer.c.scope == SCOPE)
        .order_by(pointer.c.revision.desc())
        .limit(1)
        .with_for_update()
    ).first()
