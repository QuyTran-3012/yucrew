"""Mã hóa con trỏ phân trang theo giá trị sắp xếp và ID."""

import base64
import binascii
import json
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, Row, tuple_
from sqlalchemy.sql import Select
from sqlalchemy.sql.elements import ColumnElement

from aegisflow.api.errors import ApiError


def encode_cursor(value: str | datetime, row_id: str) -> str:
    sort_value = value.isoformat() if isinstance(value, datetime) else value
    raw = json.dumps([sort_value, row_id], separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[str, str]:
    try:
        if not cursor or "=" in cursor:
            raise ValueError
        raw = base64.b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True)
        value = json.loads(raw)
        if (
            not isinstance(value, list)
            or len(value) != 2
            or not all(isinstance(x, str) and x and "\x00" not in x for x in value)
        ):
            raise ValueError
        if encode_cursor(value[0], value[1]) != cursor:
            raise ValueError
        return value[0], value[1]
    except (ValueError, UnicodeDecodeError, binascii.Error):
        raise ValueError("invalid_cursor") from None


def page(
    conn: Connection,
    statement: Select[Any],
    sort_column: ColumnElement[Any],
    id_column: ColumnElement[Any],
    *,
    cursor: str | None = None,
    limit: int = 50,
    descending: bool = False,
) -> tuple[list[Row[Any]], str | None]:
    """Đọc trang theo cặp khóa ổn định."""
    if not 1 <= limit <= 200:
        raise ApiError(422, "invalid_limit", "The limit is not valid")
    if cursor is not None:
        try:
            value, row_id = decode_cursor(cursor)
            kind = sort_column.type.python_type
            if kind is datetime:
                value = datetime.fromisoformat(value)
                if value.utcoffset() is None:
                    raise ValueError
            elif kind is int:
                value = int(value)
                if not -(2**63) <= value < 2**63:
                    raise ValueError
            elif kind is not str:
                raise ValueError
        except (ValueError, TypeError, NotImplementedError):
            raise ApiError(422, "invalid_cursor", "The cursor is not valid") from None
        key = tuple_(sort_column, id_column)
        statement = statement.where(key < (value, row_id) if descending else key > (value, row_id))
    order = (sort_column.desc(), id_column.desc()) if descending else (sort_column.asc(), id_column.asc())
    rows = list(conn.execute(statement.order_by(*order).limit(limit + 1)).all())
    more = len(rows) > limit
    rows = rows[:limit]
    next_cursor = (
        encode_cursor(rows[-1]._mapping[sort_column], rows[-1]._mapping[id_column]) if more else None
    )
    return rows, next_cursor
