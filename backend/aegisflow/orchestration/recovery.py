"""Thu hồi lượt mồ côi, quan sát ngoài giao dịch rồi quyết định đúng một lần."""

import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import Connection, Engine, Row, and_, exists, insert, or_, select, update
from sqlalchemy.exc import SQLAlchemyError

from aegisflow.api.decisions import change
from aegisflow.contracts.base import Contract
from aegisflow.contracts.entities import ErrorKind
from aegisflow.db import tables as t
from aegisflow.events import append_event
from aegisflow.orchestration.attempts import unconfirmed_runtime
from aegisflow.orchestration.claim import Lease, _time
from aegisflow.orchestration.commit import finish_failure
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.orchestration.quota_outcome import stored_error
from aegisflow.orchestration.registry import Registry
from aegisflow.orchestration.schedule import after_merge, block_request
from aegisflow.orchestration.transitions import State, advance
from aegisflow.usage.funds import FundsChanged
from aegisflow.usage.reserve import mark_unknown


def unknown_attempt(engine: Engine, project_id: str, attempt_id: str, *, now: datetime | None = None) -> None:
    """Giao dịch quỹ riêng, không giữ khóa request."""
    for retry in range(3):
        try:
            with engine.begin() as conn:
                call = conn.scalar(
                    select(t.reservation.c.id).where(
                        t.reservation.c.project_id == project_id,
                        t.reservation.c.attempt_id == attempt_id,
                    )
                )
                if call is not None:
                    mark_unknown(conn, project_id, call, now=now)
            return
        except FundsChanged:
            if retry == 2:
                raise


def sweep_unknown(engine: Engine, *, policy: EnginePolicy, now: datetime | None = None) -> None:
    with engine.connect() as conn:
        at = _time(conn, now)
        rows = conn.execute(
            select(t.reservation.c.project_id, t.reservation.c.attempt_id)
            .join(
                t.attempt,
                (t.attempt.c.project_id == t.reservation.c.project_id)
                & (t.attempt.c.id == t.reservation.c.attempt_id),
            )
            .where(
                t.reservation.c.status == "held",
                t.attempt.c.ended_at < at - timedelta(seconds=policy.worker_lost_s),
            )
        ).all()
    for row in rows:
        unknown_attempt(engine, row.project_id, row.attempt_id, now=now)


class ExpiredLease(Contract):
    project_id: str
    request_id: str
    run_id: str
    attempt_id: str
    generation: int


class Observations(Contract):
    process: Literal["stopped", "running", "unknown"]
    external: Literal["clear", "unknown"]


class RecoveryDecision(Contract):
    action: Literal["requeued", "finished", "blocked", "nothing"]
    reason: str


type Probe = Callable[[ExpiredLease], Observations]
type Lookup = Callable[[Row[Any]], tuple[Literal["confirmed", "failed", "unknown"], dict | None]]

log = logging.getLogger(__name__)


def prepare_release(engine, project_id, request_id, registry, policy, resolver):
    from aegisflow.orchestration.agent_runtime import prepare_registry

    if registry is None or policy is None:
        return None
    try:
        prepared = prepare_registry(engine, project_id, request_id, registry, resolver)
    except SQLAlchemyError:
        raise
    except Exception:
        return None
    if prepared is not None and prepared[0] is not None and resolver is None:
        return None
    return prepared


def _step(conn: Connection, expired: ExpiredLease, step: str):
    return conn.scalar(
        select(t.recovery_step.c.result).where(
            t.recovery_step.c.project_id == expired.project_id,
            t.recovery_step.c.attempt_id == expired.attempt_id,
            t.recovery_step.c.step == step,
        )
    )


def _write_step(conn: Connection, expired: ExpiredLease, step: str, result: dict, at: datetime) -> None:
    conn.execute(
        insert(t.recovery_step).values(
            project_id=expired.project_id, attempt_id=expired.attempt_id, step=step, result=result, at=at
        )
    )


def scan_expired(
    conn: Connection, *, now: datetime | None = None, limit: int | None = 50
) -> tuple[ExpiredLease, ...]:
    """Đọc lượt hết hạn và phục hồi dở dang, không giữ khóa hàng."""

    def step(name):
        return exists(
            select(t.recovery_step.c.step).where(
                t.recovery_step.c.project_id == t.attempt.c.project_id,
                t.recovery_step.c.attempt_id == t.attempt.c.id,
                t.recovery_step.c.step == name,
            )
        )

    query = (
        select(t.attempt)
        .where(
            or_(
                and_(t.attempt.c.holds_write, t.attempt.c.lease_expires_at <= _time(conn, now)),
                and_(step("fenced"), ~step("decided")),
            )
        )
        .order_by(t.attempt.c.lease_expires_at, t.attempt.c.project_id, t.attempt.c.id)
        .limit(max(0, limit) if limit is not None else None)
    )
    return tuple(_expired(row) for row in conn.execute(query))


def _expired(row: Row) -> ExpiredLease:
    return ExpiredLease(
        project_id=row.project_id,
        request_id=row.request_id,
        run_id=row.stage_run_id,
        attempt_id=row.id,
        generation=row.generation,
    )


def _lock(conn: Connection, expired: ExpiredLease):
    request = conn.execute(
        select(t.request)
        .where(t.request.c.project_id == expired.project_id, t.request.c.id == expired.request_id)
        .with_for_update()
    ).first()
    if request is None:
        return None
    # Khóa cả tập trước khi đường lỗi có thể đóng những run khác.
    for table in (t.task, t.stage_run, t.attempt):
        conn.execute(
            select(table.c.id)
            .where(table.c.project_id == expired.project_id, table.c.request_id == expired.request_id)
            .order_by(table.c.id)
            .with_for_update()
        ).all()
    run = conn.execute(
        select(t.stage_run).where(
            t.stage_run.c.project_id == expired.project_id,
            t.stage_run.c.request_id == request.id,
            t.stage_run.c.id == expired.run_id,
        )
    ).first()
    attempt = conn.execute(
        select(t.attempt).where(
            t.attempt.c.project_id == expired.project_id,
            t.attempt.c.request_id == request.id,
            t.attempt.c.stage_run_id == expired.run_id,
            t.attempt.c.id == expired.attempt_id,
            t.attempt.c.generation == expired.generation,
        )
    ).first()
    if run is None or attempt is None:
        return None
    return request, run, attempt


def fence_expired(conn: Connection, expired: ExpiredLease, *, now: datetime | None = None) -> bool:
    """Kết thúc quyền ghi trước khi quan sát tiến trình cũ."""
    locked = _lock(conn, expired)
    if locked is None or _step(conn, expired, "decided") is not None:
        return False
    if _step(conn, expired, "fenced") is not None:
        return True
    _, _, attempt = locked
    at = _time(conn, now)
    if (
        not attempt.holds_write
        or attempt.ended_at is not None
        or attempt.lease_expires_at is None
        or attempt.lease_expires_at > at
    ):
        return False
    advance(State(entity="attempt", status="active", revision=attempt.revision), "end", attempt.revision)
    change(
        conn, t.attempt, attempt, ended_at=at, outcome="failed", holds_write=False, error_kind=ErrorKind.CRASH
    )
    _write_step(conn, expired, "fenced", {"generation": expired.generation + 1}, at)
    return True


def recover(
    engine: Engine,
    expired: ExpiredLease,
    observe: Probe,
    *,
    registry: Registry,
    policy: EnginePolicy,
    now: datetime | None = None,
    resolver=None,
) -> RecoveryDecision:
    """Thu quyền ghi, đánh dấu usage riêng, quan sát rồi quyết định. Gọi lại thì đi tiếp."""
    from aegisflow.orchestration.agent_runtime import prepare_registry

    prepared = prepare_registry(
        engine, expired.project_id, expired.request_id, registry, resolver, fallback=True
    )
    if prepared is None:
        return RecoveryDecision(action="nothing", reason="snapshot_unavailable")
    pin, registry = prepared
    with engine.begin() as conn:
        current = conn.execute(
            select(t.request)
            .where(
                t.request.c.project_id == expired.project_id,
                t.request.c.id == expired.request_id,
            )
            .with_for_update()
        ).first()
        if current is None or current.agent_version != pin:
            return RecoveryDecision(action="nothing", reason="version_changed")
        if not fence_expired(conn, expired, now=now):
            decision = _step(conn, expired, "decided")
            return RecoveryDecision(
                action="nothing", reason=decision["reason"] if decision else "not_expired"
            )
    unknown_attempt(engine, expired.project_id, expired.attempt_id, now=now)
    observed = observe(expired)
    with engine.connect() as conn:
        error_kind = stored_error(conn, expired) or ErrorKind.CRASH
    with engine.begin() as conn:
        locked = _lock(conn, expired)
        if locked is None:
            return RecoveryDecision(action="nothing", reason="missing")
        decision = _step(conn, expired, "decided")
        if decision is not None:
            return RecoveryDecision(action="nothing", reason=decision["reason"])
        request, run, attempt = locked
        if request.agent_version != pin:
            return RecoveryDecision(action="nothing", reason="version_changed")
        at = _time(conn, now)
        _write_step(conn, expired, "process", {"status": observed.process}, at)
        _write_step(conn, expired, "external", {"status": observed.external}, at)
        pending = conn.scalar(
            select(
                exists().where(
                    t.external_operation.c.project_id == expired.project_id,
                    t.external_operation.c.request_id == expired.request_id,
                    t.external_operation.c.status.in_(("intended", "unknown")),
                )
            )
        )
        if request.status in ("cancelled", "failed", "blocked") or (
            request.status == "merged" and not after_merge(request)
        ):
            result = RecoveryDecision(action="finished", reason="request_terminal")
        elif (
            observed.process != "stopped"
            or observed.external == "unknown"
            or pending
            or unconfirmed_runtime(conn, expired.project_id, request.id)
        ):
            if after_merge(request):
                change(conn, t.stage_run, run, status="failed", reason="reconciliation_required")
                result = RecoveryDecision(action="finished", reason="reconciliation_required")
            else:
                block_request(conn, request, "reconciliation_required", at)
                result = RecoveryDecision(action="blocked", reason="reconciliation_required")
        else:
            lease = Lease(
                **expired.model_dump(), policy_epoch=attempt.policy_epoch, expires_at=attempt.lease_expires_at
            )
            change(conn, t.attempt, attempt, error_kind=error_kind)
            outcome = finish_failure(
                conn, lease, request, run, error_kind, registry=registry, policy=policy, at=at
            )
            result = RecoveryDecision(
                action="requeued"
                if outcome.action == "retry"
                else "blocked"
                if outcome.action == "blocked"
                else "finished",
                reason=outcome.reason or "crash",
            )
        _write_step(conn, expired, "decided", result.model_dump(), at)
        append_event(
            conn,
            expired.project_id,
            "attempt.recovered",
            {
                "actor": "worker",
                "at": at.isoformat(),
                "requestId": expired.request_id,
                "runId": expired.run_id,
                "attemptId": expired.attempt_id,
                "action": result.action,
                "reason": result.reason,
            },
            actor_id=None,
        )
        return result


def reconcile_operations(
    engine: Engine,
    lookup: Lookup,
    *,
    registry: Registry | None = None,
    policy: EnginePolicy | None = None,
    resolver=None,
    now: datetime | None = None,
) -> int:
    """Đối soát ngoài giao dịch; chỉ cập nhật thao tác chưa được giải quyết."""
    active = exists(
        select(1)
        .select_from(
            t.stage_run.join(
                t.attempt,
                (t.attempt.c.project_id == t.stage_run.c.project_id)
                & (t.attempt.c.stage_run_id == t.stage_run.c.id),
            )
        )
        .where(
            t.stage_run.c.project_id == t.external_operation.c.project_id,
            t.stage_run.c.request_id == t.external_operation.c.request_id,
            t.stage_run.c.status == "running",
            t.attempt.c.ended_at.is_(None),
        )
    )
    with engine.begin() as conn:
        operations = conn.execute(
            select(t.external_operation)
            .where(
                t.external_operation.c.status.in_(("intended", "unknown")),
                t.external_operation.c.kind.not_in(("merge", "close_pr")),
                ~active,
            )
            .order_by(t.external_operation.c.project_id, t.external_operation.c.id)
        ).all()
    from aegisflow.orchestration.claim import _REGISTRY

    settled = 0
    for operation in operations:
        try:
            status, receipt = lookup(operation)
        except Exception:
            continue
        prepared = prepare_release(
            engine, operation.project_id, operation.request_id, registry or _REGISTRY, policy, resolver
        )
        with engine.begin() as conn:
            conn.execute(
                select(t.request.c.id)
                .where(t.request.c.project_id == operation.project_id, t.request.c.id == operation.request_id)
                .with_for_update()
            )
            row = conn.execute(
                select(t.external_operation)
                .where(
                    t.external_operation.c.project_id == operation.project_id,
                    t.external_operation.c.id == operation.id,
                )
                .with_for_update()
            ).one()
            if row.status not in ("intended", "unknown"):
                continue
            conn.execute(
                update(t.external_operation)
                .where(
                    t.external_operation.c.project_id == row.project_id, t.external_operation.c.id == row.id
                )
                .values(
                    status=status,
                    receipt=receipt,
                    settled_at=_time(conn, now) if status != "unknown" else None,
                )
            )
            if status != "unknown":
                settled += 1
                _release(
                    conn,
                    operation.project_id,
                    operation.request_id,
                    prepared=prepared,
                    policy=policy or EnginePolicy(),
                    now=now,
                )
    return settled


def release_waiting(
    engine: Engine, *, registry: Registry | None, policy: EnginePolicy | None, resolver=None, now=None
) -> int:
    from aegisflow.orchestration.release import unresolved

    with engine.connect() as conn:
        waiting = conn.execute(
            select(t.request.c.project_id, t.request.c.id)
            .where(
                t.request.c.status == "blocked",
                t.request.c.blocked_reason == "reconciliation_required",
                ~unresolved(t.request.c.project_id, t.request.c.id),
            )
            .order_by(t.request.c.project_id, t.request.c.id)
            .limit(50)
        ).all()
    count = 0
    for project_id, request_id in waiting:
        try:
            prepared = prepare_release(engine, project_id, request_id, registry, policy, resolver)
            with engine.begin() as conn:
                count += bool(
                    _release(
                        conn,
                        project_id,
                        request_id,
                        prepared=prepared,
                        policy=policy or EnginePolicy(),
                        now=now,
                    )
                )
        except SQLAlchemyError as exc:
            log.warning("release_waiting: %s", type(exc).__name__)
    return count


def _release(
    conn: Connection,
    project_id: str,
    request_id: str,
    *,
    prepared,
    policy: EnginePolicy,
    now: datetime | None = None,
) -> bool | None:
    from aegisflow.orchestration.release import release

    pin, registry = prepared if prepared is not None else (None, None)
    row = conn.execute(
        select(t.request)
        .where(t.request.c.project_id == project_id, t.request.c.id == request_id)
        .with_for_update()
    ).one_or_none()
    if row is not None:
        try:
            with conn.begin_nested():
                return release(
                    conn,
                    row,
                    registry=registry if row.agent_version == pin else None,
                    policy=policy,
                    now=_time(conn, now),
                )
        except SQLAlchemyError:
            raise
        except Exception:
            if row.status == "blocked" and row.blocked_reason == "reconciliation_required":
                from aegisflow.api.decisions import change

                change(conn, t.request, row, blocked_reason="crash", updated_at=_time(conn, now))
                return True
    return False
