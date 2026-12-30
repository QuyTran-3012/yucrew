"""Đọc công tắc an toàn ngay khi lỗi kết thúc."""

from typing import Annotated

from pydantic import Field
from sqlalchemy import Connection, select

from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t


class ManagerFix(Contract):
    enabled: Annotated[bool, Field(strict=True)] = True
    perTask: Annotated[int, Field(strict=True, ge=1, le=5)] = 3
    perRequest: Annotated[int, Field(strict=True, ge=1, le=30)] = 10


def read(conn: Connection) -> ManagerFix:
    value = conn.scalar(select(t.safe_setting.c.value).where(t.safe_setting.c.key == "manager_fix"))
    return ManagerFix.model_validate(value) if value is not None else ManagerFix()
