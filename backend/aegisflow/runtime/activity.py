"""Nhật ký ngắn của lượt chạy cho trang xem: agent vừa đọc, ghi hay chạy gì, không có nội dung."""

import threading
from collections import OrderedDict
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Engine, update

from aegisflow.context.projection import mask_secrets
from aegisflow.db.tables import attempt

KEEP = 30
MAX_LABEL = 200


@dataclass(frozen=True)
class Activity:
    id: str
    label: str
    started: float
    exit_code: int | None = None
    error: str | None = None
    ended: float | None = None


def _label(text: str) -> str:
    # Che trước khi cắt và gộp dòng: cắt giữa một khóa thì bộ dò không còn nhận ra.
    masked = mask_secrets(text.encode(errors="replace")).decode(errors="replace")
    line = " ".join(masked.split())
    return line if len(line) <= MAX_LABEL else line[: MAX_LABEL - 1] + "…"


class ActivityLog:
    def __init__(self, engine: Engine, project_id: str, attempt_id: str):
        self._engine, self._project_id, self._attempt_id = engine, project_id, attempt_id
        self._rows: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._lock = threading.Lock()

    def __call__(self, activity: Activity) -> None:
        with self._lock:
            self._rows[activity.id] = {
                "command": _label(activity.label),
                "result": activity.error,
                "exitCode": activity.exit_code,
                "durationSeconds": (
                    None if activity.ended is None else round(activity.ended - activity.started, 1)
                ),
                "startedAt": datetime.fromtimestamp(activity.started, UTC).isoformat(),
            }
            while len(self._rows) > KEEP:
                self._rows.popitem(last=False)
            with self._engine.begin() as conn:
                conn.execute(
                    update(attempt)
                    .where(
                        attempt.c.project_id == self._project_id,
                        attempt.c.id == self._attempt_id,
                        attempt.c.ended_at.is_(None),
                    )
                    .values(commands=list(self._rows.values()))
                )
