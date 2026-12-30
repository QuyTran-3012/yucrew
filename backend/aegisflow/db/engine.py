"""Kết nối Postgres và ETag của một hàng."""

import hashlib

from sqlalchemy import Connection, Engine, create_engine, text


def make_engine(url: str) -> Engine:
    # hide_parameters: lỗi và log SQL không được lặp lại dữ liệu gửi lên.
    return create_engine(url, pool_pre_ping=True, hide_parameters=True, connect_args={"connect_timeout": 5})


def bound_locks(conn: Connection) -> None:
    """Việc bảo trì không chờ khóa quá 2 giây trong giao dịch này.

    Worker bị đóng băng vẫn giữ khóa của nó; chờ theo thì worker còn lại không thu hồi được việc.
    """
    conn.execute(text("SET LOCAL lock_timeout = '2s'"))


def etag_of(object_id: str, revision: int) -> str:
    return f'"{hashlib.sha256(object_id.encode()).hexdigest()[:24]}:{revision}"'
