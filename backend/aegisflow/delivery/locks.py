"""Khóa phiên riêng, dùng chung cho mọi thao tác của repository."""

from collections.abc import Iterator
from contextlib import contextmanager, suppress
from hashlib import sha256

from sqlalchemy import Engine, text


@contextmanager
def repository_lock(engine: Engine, repository_id: str, *, wait: bool = False) -> Iterator[bool]:
    key = int.from_bytes(sha256(repository_id.encode()).digest()[:8], "big", signed=True)
    conn = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    acquired = False
    try:
        if wait:
            conn.execute(text("SELECT pg_advisory_lock(:key)"), {"key": key})
            acquired = True
        else:
            acquired = bool(conn.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": key}))
        yield acquired
    finally:
        # Nhả ngay trên chính kết nối này: PostgreSQL kết thúc phiên chậm một nhịp sau khi ngắt.
        if acquired:
            with suppress(Exception):
                conn.scalar(text("SELECT pg_advisory_unlock(:key)"), {"key": key})
        # Hủy kết nối vật lý để pool không giữ khóa phiên. Lỗi dọn không được che lỗi của thân.
        with suppress(Exception):
            conn.invalidate()
        with suppress(Exception):
            conn.close()
