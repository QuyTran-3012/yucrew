"""Ghi tín hiệu từ chối bất biến trước khi tất toán usage."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import Connection, Engine, func, select
from sqlalchemy.dialects.postgresql import insert

from aegisflow.contracts.entities import ErrorKind
from aegisflow.db import tables as t
from aegisflow.runtime.refusal import Refusal

if TYPE_CHECKING:
    from aegisflow.orchestration.claim import Lease
    from aegisflow.orchestration.recovery import ExpiredLease

MAX_RESET_AHEAD = timedelta(days=8)
_ERRORS = {
    "quota": ErrorKind.QUOTA,
    "rate_limit": ErrorKind.QUOTA,
    "auth": ErrorKind.AUTH,
    "model_not_allowed": ErrorKind.CRASH,
    "unknown": ErrorKind.CRASH,
}


def trusted_reset(value: object, at: datetime) -> datetime | None:
    if not isinstance(value, datetime) or value.tzinfo is None:
        return None
    return value if at < value <= at + MAX_RESET_AHEAD else None


def stored_error(conn: Connection, lease: Lease | ExpiredLease) -> ErrorKind | None:
    kind = conn.scalar(
        select(t.attempt_quota_outcome.c.kind).where(
            t.attempt_quota_outcome.c.project_id == lease.project_id,
            t.attempt_quota_outcome.c.attempt_id == lease.attempt_id,
            t.attempt_quota_outcome.c.generation == lease.generation,
        )
    )
    return _ERRORS.get(kind) if kind is not None else None


def record_outcome(
    engine: Engine,
    lease: Lease | ExpiredLease,
    kind: str,
    source: str,
    reset: object = None,
    *,
    now: datetime | None = None,
) -> None:
    with engine.begin() as conn:
        runtime = conn.execute(
            select(t.runtime_attempt).where(
                t.runtime_attempt.c.project_id == lease.project_id,
                t.runtime_attempt.c.attempt_id == lease.attempt_id,
            )
        ).one_or_none()
        # Lượt mô phỏng và dữ liệu cũ chưa ghim tài khoản không có kết quả quota.
        if runtime is None or runtime.account_id is None or runtime.account_epoch is None:
            return
        at = now if now is not None else conn.execute(select(func.clock_timestamp())).scalar_one()
        conn.execute(
            insert(t.attempt_quota_outcome)
            .values(
                project_id=lease.project_id,
                attempt_id=lease.attempt_id,
                generation=lease.generation,
                kind=kind,
                source_code=source,
                account_id=runtime.account_id,
                account_epoch=runtime.account_epoch,
                recorded_at=at,
                reset_at=trusted_reset(reset, at) if kind in ("quota", "rate_limit") else None,
            )
            .on_conflict_do_nothing(index_elements=["project_id", "attempt_id", "generation"])
        )


def record_refusal(
    engine: Engine,
    lease: Lease | ExpiredLease,
    refusal: Refusal | None,
    *,
    now: datetime | None = None,
) -> None:
    if refusal is not None:
        record_outcome(
            engine,
            lease,
            "model_not_allowed" if refusal.kind == "model" else refusal.kind,
            refusal.source,
            refusal.resets_at,
            now=now,
        )
