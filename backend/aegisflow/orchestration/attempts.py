"""Bộ đếm lượt thử thêm của request, không đặt lại khi restart hay tạo stage run mới."""

from datetime import datetime
from typing import Any, Literal
from uuid import uuid4

from sqlalchemy import func, insert, or_, select, update
from sqlalchemy.engine import Connection

from aegisflow.contracts.base import Contract
from aegisflow.contracts.entities import ErrorKind
from aegisflow.db import tables
from aegisflow.orchestration.registry import Registry

type Cause = Literal[
    "temporary",
    "scope",
    "repro",
    "fix",
    "design_check",
    "browser_qa",
    "review",
    "owner",
    "manager",
    "quota",
]
type Reason = Literal["retry_limit", "not_retryable", "reconciliation_required"]

# Trần và phạm vi của từng nguyên nhân tự động.
_LIMITS: dict[Cause, tuple[int, str]] = {
    "temporary": (1, "job"),
    "scope": (1, "job"),
    "repro": (1, "job"),
    "fix": (2, "task"),
    "design_check": (2, "request"),
    "browser_qa": (1, "request"),
    "review": (1, "request"),
}


class Grant(Contract):
    id: str
    project_id: str
    request_id: str


class Refused(Contract):
    reason: Reason


def cause_for(error_kind: ErrorKind | None) -> Cause | None:
    return {
        ErrorKind.TIMEOUT: "temporary",
        ErrorKind.CRASH: "temporary",
        ErrorKind.PREVIEW_UNAVAILABLE: "temporary",
        ErrorKind.ARTIFACT_INVALID: "temporary",
        ErrorKind.SCOPE_VIOLATION: "scope",
        ErrorKind.TEST_FAIL: "fix",
        ErrorKind.NO_CHANGE: "fix",
        ErrorKind.DESIGN_CHECK_FAIL: "design_check",
        ErrorKind.QA_FAIL: "browser_qa",
        ErrorKind.REVIEW_CHANGES: "review",
    }.get(error_kind)  # type: ignore[return-value]


def unconfirmed_runtime(conn: Connection, project_id: str, request_id: str) -> bool:
    """Không cấp lượt mới khi tiến trình cũ chưa được xác nhận dừng."""
    return (
        conn.execute(
            select(tables.runtime_attempt.c.attempt_id)
            .join(
                tables.attempt,
                (tables.attempt.c.project_id == tables.runtime_attempt.c.project_id)
                & (tables.attempt.c.id == tables.runtime_attempt.c.attempt_id),
            )
            .where(
                tables.attempt.c.project_id == project_id,
                tables.attempt.c.request_id == request_id,
                or_(
                    tables.runtime_attempt.c.closed_at.is_(None),
                    tables.runtime_attempt.c.extinction.is_distinct_from("confirmed"),
                ),
            )
            .limit(1)
        ).first()
        is not None
    )


def authorize_extra_attempt(
    conn: Connection,
    request_row: Any,
    logical_job: str,
    cause: Cause | None,
    *,
    registry: Registry,
    task_id: str | None = None,
    now: datetime | None = None,
    event_key: str | None = None,
    stage_run_id: str | None = None,
) -> Grant | Refused:
    """Bên gọi phải giữ khóa hàng request đến hết giao dịch."""
    project_id, request_id = request_row.project_id, request_row.id
    rg = tables.retry_grant
    base = (rg.c.project_id == project_id, rg.c.request_id == request_id)
    run = conn.scalar(
        select(tables.stage_run.c.id).where(
            tables.stage_run.c.project_id == project_id,
            tables.stage_run.c.request_id == request_id,
            tables.stage_run.c.id == (stage_run_id or logical_job),
        )
    )
    if event_key is None and run is not None:
        generation = conn.scalar(
            select(func.max(tables.attempt.c.generation)).where(
                tables.attempt.c.project_id == project_id, tables.attempt.c.stage_run_id == run
            )
        )
        if generation is not None:
            event_key = f"extra_attempt:{run}:{generation}:{cause or 'not_retryable'}"
    if event_key is None and cause == "owner":
        event_key = f"extra_attempt:{request_id}:{logical_job}:owner"
    if event_key is not None:
        previous = conn.execute(
            select(tables.manager_decision).where(
                tables.manager_decision.c.project_id == project_id,
                tables.manager_decision.c.event_key == event_key,
            )
        ).first()
        if previous is not None:
            if previous.action != "granted":
                return Refused(reason=previous.action)
            grant_id = conn.scalar(
                select(rg.c.id).where(
                    *base,
                    rg.c.logical_job == logical_job,
                    rg.c.cause == previous.cause,
                    rg.c.ordinal == previous.after["grant_ordinal"],
                )
            )
            if grant_id is None:
                raise ValueError("decision_grant_missing")
            return Grant(id=grant_id, project_id=project_id, request_id=request_id)
    maximum = registry.workflows[request_row.workflow].max_extra_attempts_per_request
    # Đọc lại: hàng của bên gọi có thể cũ hơn lần cấp trước trong cùng giao dịch.
    total = conn.scalars(
        select(tables.request.c.extra_attempts).where(
            tables.request.c.project_id == project_id, tables.request.c.id == request_id
        )
    ).one()
    before = total
    ordinal = None
    result: Grant | Refused
    if unconfirmed_runtime(conn, project_id, request_id):
        result = Refused(reason="reconciliation_required")
    elif (
        cause is None
        or cause not in (*_LIMITS, "owner", "manager", "quota")
        or (cause == "fix" and task_id is None)
    ):
        result = Refused(reason="not_retryable")
    else:
        same = (*base, rg.c.logical_job == logical_job, rg.c.cause == cause)
        pending = conn.execute(
            select(rg.c.id, rg.c.ordinal).where(*same, rg.c.stage_run_id.is_(None))
        ).first()
        if pending and cause not in ("owner", "manager"):
            ordinal = pending.ordinal
            result = Grant(id=pending.id, project_id=project_id, request_id=request_id)
        else:
            limit, scope = _LIMITS.get(cause, (0, "owner"))
            conditions = [*base, rg.c.cause == cause]
            if scope == "job":
                conditions.append(rg.c.logical_job == logical_job)
            elif scope == "task":
                conditions.append(rg.c.task_id == task_id)
            count = conn.scalar(select(func.count()).select_from(rg).where(*conditions)) or 0
            if cause not in ("owner", "manager") and (
                total >= maximum or (cause != "quota" and count >= limit)
            ):
                result = Refused(reason="retry_limit")
            else:
                ordinal = (conn.scalar(select(func.max(rg.c.ordinal)).where(*same)) or 0) + 1
                result = Grant(id=uuid4().hex, project_id=project_id, request_id=request_id)
                values: dict[str, Any] = dict(
                    project_id=project_id,
                    request_id=request_id,
                    id=result.id,
                    task_id=task_id,
                    logical_job=logical_job,
                    cause=cause,
                    ordinal=ordinal,
                )
                if now is not None:
                    values["at"] = now
                conn.execute(insert(rg).values(**values))
                if cause not in ("owner", "manager"):
                    conn.execute(
                        update(tables.request)
                        .where(tables.request.c.project_id == project_id, tables.request.c.id == request_id)
                        .values(extra_attempts=tables.request.c.extra_attempts + 1)
                    )
                    total += 1
    decision: dict[str, Any] = dict(
        project_id=project_id,
        request_id=request_id,
        id=uuid4().hex,
        code="extra_attempt",
        stage_run_id=run,
        rule="extra_attempt."
        + (cause if cause in (*_LIMITS, "owner", "manager", "quota") else "not_retryable"),
        before={"extra_attempts": before},
        after={"extra_attempts": total, "allowed": isinstance(result, Grant)}
        | ({"grant_ordinal": ordinal} if ordinal is not None else {}),
        event_key=event_key,
        cause=cause if cause in (*_LIMITS, "owner", "manager", "quota") else "not_retryable",
        action="granted" if isinstance(result, Grant) else result.reason,
        remaining_retries=max(0, maximum - total),
    )
    if now is not None:
        decision["at"] = now
    conn.execute(insert(tables.manager_decision).values(**decision))
    return result


def use_grant(conn: Connection, grant: Grant, stage_run_id: str) -> None:
    """Gắn quyền chưa dùng vào stage run trong giao dịch của bên gọi."""
    rg = tables.retry_grant
    updated = conn.execute(
        update(rg)
        .where(
            rg.c.project_id == grant.project_id,
            rg.c.request_id == grant.request_id,
            rg.c.id == grant.id,
            rg.c.stage_run_id.is_(None),
        )
        .values(stage_run_id=stage_run_id)
    )
    if updated.rowcount != 1:
        raise ValueError("grant_not_pending")
