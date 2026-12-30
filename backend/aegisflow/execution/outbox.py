"""Xử lý outbox theo từng giao dịch."""

from collections.abc import Callable, Mapping
from datetime import UTC, datetime

from sqlalchemy import ColumnElement, Connection, Engine, Row, exists, select, update
from sqlalchemy.exc import DBAPIError

from aegisflow.db.tables import manager_question, outbox, request, service_state, stage_run
from aegisflow.events import append_event

Handler = Callable[[Connection, Row, datetime], None]


class LeaveQueued(Exception):
    """Giữ mục trong hàng đợi để một giao dịch sau xử lý."""


def drain(
    engine: Engine,
    handlers: Mapping[str, Handler],
    *,
    give_up: Mapping[str, Handler] | None = None,
    limit: int = 50,
    now: datetime | None = None,
    only_if: ColumnElement[bool] | None = None,
) -> int:
    """Xử lý tối đa `limit` mục và trả số mục xong. `give_up` dọn trạng thái của mục đã lỗi ba lần."""
    finished = 0
    seen: list[int] = []
    for _ in range(limit):
        with engine.begin() as conn:
            paused_request = exists(
                select(1).where(
                    request.c.project_id == outbox.c.project_id,
                    request.c.id == outbox.c.payload["request_id"].astext,
                    request.c.status.in_(("paused", "blocked")),
                    ~(
                        (request.c.status == "blocked")
                        & (request.c.blocked_reason == "manager_question")
                        & (outbox.c.topic == "stage.ready")
                        & select(stage_run.c.id)
                        .where(
                            stage_run.c.project_id == request.c.project_id,
                            stage_run.c.request_id == request.c.id,
                            stage_run.c.id == outbox.c.payload["run_id"].astext,
                            stage_run.c.reason == "manager_independent",
                            manager_question.c.project_id == request.c.project_id,
                            manager_question.c.request_id == request.c.id,
                            manager_question.c.closed_at.is_(None),
                            stage_run.c.task_id != manager_question.c.task_id,
                        )
                        .exists()
                    ),
                )
            )
            paused_service = exists(select(1).where(service_state.c.paused.is_(True)))
            statement = (
                select(outbox)
                .where(
                    outbox.c.done_at.is_(None),
                    outbox.c.failed_at.is_(None),
                    outbox.c.topic.in_(handlers),
                    outbox.c.id.not_in(seen),
                    ~paused_request,
                    ~paused_service,
                )
                .order_by(outbox.c.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if only_if is not None:
                statement = statement.where(only_if)
            item = conn.execute(statement).first()
            if item is None:
                break
            seen.append(item.id)
            at = now or datetime.now(UTC)
            try:
                with conn.begin_nested():
                    handlers[item.topic](conn, item, at)
            except LeaveQueued:
                continue
            except Exception as error:
                if isinstance(error, DBAPIError) and error.connection_invalidated:
                    raise
                tries = item.tries + 1
                values = {"tries": tries, "error_code": type(error).__name__}
                if tries >= 3:
                    values["failed_at"] = at
                conn.execute(update(outbox).where(outbox.c.id == item.id).values(**values))
                if tries >= 3:
                    if cleanup := (give_up or {}).get(item.topic):
                        cleanup(conn, item, at)
                    append_event(
                        conn,
                        item.project_id,
                        "outbox_failed",
                        {
                            "actor": "worker",
                            "at": at.isoformat(),
                            "topic": item.topic,
                            "outboxId": item.id,
                        },
                        actor_id=None,
                    )
            else:
                conn.execute(update(outbox).where(outbox.c.id == item.id).values(done_at=at))
                finished += 1
    return finished
