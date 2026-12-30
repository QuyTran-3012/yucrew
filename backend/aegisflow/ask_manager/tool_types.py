"""Hợp đồng kết quả của các hàm đọc."""

from datetime import datetime

from aegisflow.ask_manager.sources import Source
from aegisflow.contracts.base import Contract, digest_of

MAX_ROWS = 20
Cell = str | int | float | bool | None


class ToolResult(Contract):
    name: str
    columns: tuple[str, ...]
    rows: tuple[tuple[Cell, ...], ...]
    text: str | None = None
    more: bool = False
    sources: tuple[Source, ...]
    as_of: datetime

    def digest(self) -> str:
        return digest_of(self, {"as_of"})
