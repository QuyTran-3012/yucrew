"""Đo dữ liệu không chạy thêm công cụ."""

import os
from collections.abc import Callable
from pathlib import Path

from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError


def database_bytes(engine: Engine) -> int:
    with engine.connect() as conn:
        return int(conn.execute(text("SELECT pg_database_size(current_database())")).scalar_one())


def blob_bytes(root: Path) -> int:
    if root.is_symlink() or not root.is_dir():
        raise OSError("invalid blob directory")
    total = 0

    def fail(error: OSError) -> None:
        raise error

    for directory, dirs, files in os.walk(root, followlinks=False, onerror=fail):
        dirs[:] = [name for name in dirs if not (Path(directory) / name).is_symlink()]
        for name in files:
            path = Path(directory) / name
            if not path.is_symlink():
                total += path.stat().st_size
    return total


class DataSizeCache:
    def __init__(self, root: Path, database_size: Callable[[], int]):
        self.root = root
        self.database_size = database_size
        self.value: int | None = None
        self.measured_at: float | None = None

    def get(self, now: float) -> int | None:
        if self.measured_at is None or now - self.measured_at >= 600:
            self.measured_at = now
            try:
                self.value = self.database_size() + blob_bytes(self.root)
            except (OSError, SQLAlchemyError):
                self.value = None
        return self.value
