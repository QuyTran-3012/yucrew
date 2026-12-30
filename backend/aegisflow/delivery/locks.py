"""Khóa phiên riêng, dùng chung cho mọi thao tác của repository."""

from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import sha256

from sqlalchemy import Engine, text


@contextmanager
def repository_lock(engine: Engine, repository_id: str) -> Iterator[bool]:
    key = int.from_bytes(sha256(repository_id.encode()).digest()[:8], "big", signed=True)
    conn = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    try:
        yield bool(conn.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": key}))
    finally:
        # Hủy kết nối vật lý để pool không giữ khóa phiên.
        conn.invalidate()
        conn.close()
