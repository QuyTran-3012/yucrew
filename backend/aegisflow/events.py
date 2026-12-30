"""Ghi event và outbox trong giao dịch của lệnh đang chạy. Payload chỉ chứa metadata."""

from collections.abc import Mapping
from typing import Any

from sqlalchemy import Connection, func, insert, select, update

from aegisflow.contracts.entities import Attempt
from aegisflow.db.tables import event, outbox, stream_counter

CHANNEL = "aegisflow_event"
SCHEMA_VERSION = "1"


def append_event(
    conn: Connection,
    project_id: str,
    type: str,
    payload: Mapping[str, Any],
    *,
    actor_id: str | None,
    attempt: Attempt | None = None,
) -> int:
    """Thêm event kế tiếp của project và trả số thứ tự.

    Khóa hàng stream_counter đến hết giao dịch nên phải gọi sau mọi khóa hàng khác.
    """
    seq = conn.execute(
        update(stream_counter)
        .where(stream_counter.c.project_id == project_id)
        .values(last_seq=stream_counter.c.last_seq + 1)
        .returning(stream_counter.c.last_seq)
    ).scalar_one()
    conn.execute(
        insert(event).values(
            project_id=project_id,
            stream_seq=seq,
            schema_version=SCHEMA_VERSION,
            type=type,
            payload=dict(payload),
            actor_id=actor_id,
            attempt_id=attempt.attempt_id if attempt else None,
            generation=attempt.generation if attempt else None,
            policy_epoch=attempt.policy_epoch if attempt else None,
        )
    )
    # Postgres chỉ phát thông báo khi commit; người nghe tự đọc lại bảng event.
    conn.execute(select(func.pg_notify(CHANNEL, "")))
    return seq


def append_events(
    conn: Connection,
    project_ids: tuple[str, ...],
    type: str,
    payload: Mapping[str, Any],
    *,
    actor_id: str | None,
) -> None:
    projects = tuple(sorted(set(project_ids)))
    if not projects:
        return
    locked = tuple(
        conn.scalars(
            select(stream_counter.c.project_id)
            .where(stream_counter.c.project_id.in_(projects))
            .order_by(stream_counter.c.project_id)
            .with_for_update()
        )
    )
    if locked != projects:
        raise ValueError("stream_missing")
    rows = conn.execute(
        update(stream_counter)
        .where(stream_counter.c.project_id.in_(projects))
        .values(last_seq=stream_counter.c.last_seq + 1)
        .returning(stream_counter.c.project_id, stream_counter.c.last_seq)
    ).all()
    conn.execute(
        insert(event),
        [
            {
                "project_id": row.project_id,
                "stream_seq": row.last_seq,
                "schema_version": SCHEMA_VERSION,
                "type": type,
                "payload": dict(payload),
                "actor_id": actor_id,
            }
            for row in rows
        ],
    )
    conn.execute(select(func.pg_notify(CHANNEL, "")))


def enqueue(
    conn: Connection, project_id: str, topic: str, dedupe_key: str, payload: Mapping[str, Any]
) -> None:
    conn.execute(
        insert(outbox).values(
            project_id=project_id, topic=topic, dedupe_key=dedupe_key, payload=dict(payload)
        )
    )
