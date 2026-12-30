"""Thời gian chủ động của request, không tính chờ phê duyệt."""

from datetime import datetime

from sqlalchemy import Connection, func, select

from aegisflow.db import tables as t


def active_seconds(conn: Connection, project_id: str, request_id: str, now: datetime) -> float:
    elapsed = func.extract("epoch", func.coalesce(t.attempt.c.ended_at, now) - t.attempt.c.started_at)
    return float(
        conn.scalar(
            select(func.coalesce(func.sum(func.greatest(elapsed, 0)), 0)).where(
                t.attempt.c.project_id == project_id,
                t.attempt.c.request_id == request_id,
                t.attempt.c.started_at.is_not(None),
            )
        )
        or 0
    )
