"""Chốt bằng chứng quota và lượt thử tiếp theo trong giao dịch công việc."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import Connection, select, update
from sqlalchemy.dialects.postgresql import insert

from aegisflow.db import tables as t
from aegisflow.orchestration.attempts import Grant, authorize_extra_attempt
from aegisflow.orchestration.quota_outcome import trusted_reset
from aegisflow.orchestration.registry import Registry
from aegisflow.orchestration.schedule import after_merge, block_request

if TYPE_CHECKING:
    from aegisflow.orchestration.claim import Lease
    from aegisflow.orchestration.commit import FailureOutcome


# Chờ khi CLI không cho biết giờ mở lại: lần đầu, rồi các lần thử sau.
FIRST_WAIT = timedelta(minutes=30)
RETRY_WAIT = timedelta(hours=1)


def _scope(lease):
    return (
        t.attempt_quota_outcome.c.project_id == lease.project_id,
        t.attempt_quota_outcome.c.attempt_id == lease.attempt_id,
        t.attempt_quota_outcome.c.generation == lease.generation,
    )


def _probe(account, lease):
    return (account.probe_project_id, account.probe_attempt_id) == (lease.project_id, lease.attempt_id)


def _release() -> dict[str, Any]:
    return dict(probe_project_id=None, probe_attempt_id=None, probe_lease_expires_at=None)


def _mark(conn, lease, attempt, outcome, at):
    account = conn.execute(
        select(t.runtime_account).where(t.runtime_account.c.id == outcome.account_id).with_for_update()
    ).one()
    if account.epoch != outcome.account_epoch:
        return
    values = _release() if _probe(account, lease) else {}
    reset = trusted_reset(outcome.reset_at, outcome.recorded_at)
    if outcome.kind == "quota":
        first = account.quota_exhausted_at or outcome.recorded_at
        due = (
            reset + timedelta(seconds=60)
            if reset
            else (at + RETRY_WAIT if _probe(account, lease) else first + FIRST_WAIT)
        )
        if account.next_try_at is not None:
            due = max(due, account.next_try_at, at)
        values.update(
            quota_exhausted_at=first, quota_reset_at=reset or account.quota_reset_at, next_try_at=due
        )
    elif outcome.kind == "rate_limit":
        due = reset or outcome.recorded_at + timedelta(seconds=60)
        values["rate_limited_until"] = max(due, account.rate_limited_until or due)
    elif outcome.kind == "auth":
        values.update(
            needs_signin_at=account.needs_signin_at or outcome.recorded_at, needs_signin_code="auth"
        )
    elif outcome.kind == "model_not_allowed":
        conn.execute(
            insert(t.runtime_account_model)
            .values(
                account_id=account.id,
                model=attempt.model,
                status="not_allowed",
                allowed=False,
                source="run",
                checked_at=outcome.recorded_at,
            )
            .on_conflict_do_update(
                index_elements=["account_id", "model"],
                set_=dict(status="not_allowed", source="run", checked_at=outcome.recorded_at),
            )
        )
    if values:
        conn.execute(update(t.runtime_account).where(t.runtime_account.c.id == account.id).values(**values))


def settle_refusal(
    conn: Connection, lease: Lease, request, run, attempt, *, registry: Registry, at: datetime
) -> FailureOutcome | None:
    from aegisflow.orchestration.commit import FailureOutcome, _move, _retry_run, _row

    if attempt.account_id is None:
        return None
    outcome = conn.execute(
        select(t.attempt_quota_outcome).where(
            *_scope(lease),
            t.attempt_quota_outcome.c.consumed_by_decision_id.is_(None),
        )
    ).first()
    if outcome is None or outcome.kind in ("unknown", "available"):
        return None
    _mark(conn, lease, attempt, outcome, at)
    step = conn.execute(
        select(t.logical_step_account)
        .where(
            t.logical_step_account.c.project_id == lease.project_id,
            t.logical_step_account.c.request_id == request.id,
            t.logical_step_account.c.step_index == run.step_index,
        )
        .order_by(t.logical_step_account.c.plan_version.desc())
        .limit(1)
    ).one()
    key = dict(
        project_id=lease.project_id,
        request_id=request.id,
        plan_version=step.plan_version,
        step_index=run.step_index,
    )
    if outcome.kind in ("quota", "auth", "model_not_allowed"):
        conn.execute(
            insert(t.logical_step_account_tried)
            .values(
                **key,
                round_no=step.round_no,
                account_id=outcome.account_id,
                model=attempt.model if outcome.kind == "model_not_allowed" else None,
                tried_at=at,
            )
            .on_conflict_do_nothing()
        )
    if outcome.kind == "quota":
        conn.execute(
            update(t.logical_step_account)
            .where(*(getattr(t.logical_step_account.c, name) == value for name, value in key.items()))
            .values(quota_retries=step.quota_retries + 1)
        )
    event_key = f"quota:{lease.attempt_id}:{lease.generation}"
    grant = authorize_extra_attempt(
        conn,
        request,
        run.id,
        "quota",
        registry=registry,
        task_id=run.task_id,
        now=at,
        event_key=event_key,
    )
    decision_id = conn.scalar(
        select(t.manager_decision.c.id).where(
            t.manager_decision.c.project_id == lease.project_id,
            t.manager_decision.c.event_key == event_key,
        )
    )
    conn.execute(
        update(t.attempt_quota_outcome)
        .where(*_scope(lease))
        .values(
            consumed_by_decision_id=decision_id,
            consumed_at=at,
        )
    )
    if isinstance(grant, Grant):
        _retry_run(conn, lease, request, run, grant, None)
        return FailureOutcome(action="retry", next_run_ids=(run.id,))
    reason = "auth" if outcome.kind == "auth" else "quota"
    _move(conn, t.stage_run, run, "fail", reason=reason)
    if run.task_id is not None:
        _move(conn, t.task, _row(conn, t.task, lease, run.task_id), "fail")
    if after_merge(request):
        return FailureOutcome(action="failed", reason=reason)
    block_request(conn, request, reason, at)
    return FailureOutcome(action="blocked", reason=reason)


def settle_answer(conn: Connection, lease: Lease, attempt, *, at: datetime) -> None:
    """Chỉ usage đã tất toán chứng minh câu trả lời; probe không trả lời được nhả."""
    if attempt.account_id is None:
        return
    refusal = conn.execute(select(t.attempt_quota_outcome).where(*_scope(lease))).first()
    if refusal is not None and refusal.kind != "unknown":
        return
    account = conn.execute(
        select(t.runtime_account)
        .where(
            t.runtime_account.c.id == attempt.account_id,
        )
        .with_for_update()
    ).one()
    if account.epoch != attempt.account_epoch:
        return
    probe = _probe(account, lease)
    if not probe and (account.quota_exhausted_at is None or account.quota_exhausted_at > attempt.started_at):
        return
    settled = (
        conn.scalar(
            select(t.reservation.c.status).where(
                t.reservation.c.project_id == lease.project_id,
                t.reservation.c.attempt_id == lease.attempt_id,
            )
        )
        == "settled"
    )
    receipts = conn.scalars(
        select(t.usage_record.c.payload).where(
            t.usage_record.c.project_id == lease.project_id,
            t.usage_record.c.attempt_id == lease.attempt_id,
        )
    )
    answered = (
        refusal is None
        and settled
        and any(
            (item.get("output_total") or 0) > 0 and item.get("provider") != "simulated" for item in receipts
        )
    )
    if answered:
        conn.execute(
            insert(t.attempt_quota_outcome)
            .values(
                project_id=lease.project_id,
                attempt_id=lease.attempt_id,
                generation=lease.generation,
                account_id=account.id,
                account_epoch=account.epoch,
                kind="available",
                source_code="run",
                recorded_at=at,
            )
            .on_conflict_do_nothing()
        )
        values = dict(quota_exhausted_at=None, quota_reset_at=None, next_try_at=None)
        if probe:
            values.update(_release())
        conn.execute(update(t.runtime_account).where(t.runtime_account.c.id == account.id).values(**values))
    elif probe:
        conn.execute(
            update(t.runtime_account)
            .where(t.runtime_account.c.id == account.id)
            .values(
                **_release(),
                next_try_at=at + timedelta(minutes=30),
            )
        )


def _live(conn, request):
    from aegisflow.orchestration.relay import _service_paused

    return (
        request is not None
        and not request.draft
        and (request.status in ("planning", "running") or after_merge(request))
        and not _service_paused(conn)
    )


def _waiting_run(conn, project_id, request_id, run_id=None):
    query = select(t.stage_run).where(
        t.stage_run.c.project_id == project_id,
        t.stage_run.c.request_id == request_id,
        t.stage_run.c.status == "queued",
        t.stage_run.c.reason.in_(("quota", "busy")),
    )
    if run_id is not None:
        query = query.where(t.stage_run.c.id == run_id)
    return conn.execute(
        query.order_by(t.stage_run.c.step_index, t.stage_run.c.id).limit(1).with_for_update()
    ).first()


def _wake_locked(conn, run):
    from sqlalchemy import func, text

    from aegisflow.orchestration.relay import defer_run

    conn.execute(
        update(t.stage_run)
        .where(t.stage_run.c.project_id == run.project_id, t.stage_run.c.id == run.id)
        .values(not_before=None)
    )
    moved = conn.execute(
        text("""
        UPDATE procrastinate_jobs SET scheduled_at = NULL
        WHERE status = 'todo' AND queueing_lock LIKE :key RETURNING id
    """),
        {"key": f"run:{run.id}:%"},
    ).first()
    if moved is None:
        generation = conn.scalar(
            select(func.coalesce(func.max(t.attempt.c.generation), 0) + 1).where(
                t.attempt.c.project_id == run.project_id, t.attempt.c.stage_run_id == run.id
            )
        )
        defer_run(conn, run.project_id, run.id, generation)


def wake(
    conn: Connection, project_id: str, request_id: str, run_id: str, *, now: datetime | None = None
) -> bool:
    """Đánh thức run và job cùng giao dịch, sau khi kiểm request dưới khóa."""
    request = conn.execute(
        select(t.request)
        .where(t.request.c.project_id == project_id, t.request.c.id == request_id)
        .with_for_update()
    ).first()
    run = _waiting_run(conn, project_id, request_id, run_id)
    if not _live(conn, request) or run is None:
        return False
    _wake_locked(conn, run)
    return True


def try_now(conn: Connection, project_id: str, request_id: str, *, now: datetime | None = None) -> str:
    from sqlalchemy import func

    request = conn.execute(
        select(t.request)
        .where(t.request.c.project_id == project_id, t.request.c.id == request_id)
        .with_for_update()
    ).first()
    if not _live(conn, request):
        return "not_live"
    run = _waiting_run(conn, project_id, request_id)
    if run is None:
        return "not_waiting"
    pinned = conn.scalar(
        select(t.logical_step_account.c.pinned_account_id)
        .where(
            t.logical_step_account.c.project_id == project_id,
            t.logical_step_account.c.request_id == request_id,
            t.logical_step_account.c.step_index == run.step_index,
            t.logical_step_account.c.stage_id == run.stage_id,
        )
        .order_by(t.logical_step_account.c.plan_version.desc())
        .limit(1)
    )
    account = (
        conn.execute(
            select(t.runtime_account).where(t.runtime_account.c.id == pinned).with_for_update()
        ).first()
        if pinned is not None
        else None
    )
    at = now or conn.scalar(select(func.clock_timestamp()))
    if account is not None:
        if account.probe_attempt_id is not None and (
            account.probe_lease_expires_at is None or account.probe_lease_expires_at > at
        ):
            return "probe_running"
        if account.quota_exhausted_at is not None:
            conn.execute(
                update(t.runtime_account).where(t.runtime_account.c.id == account.id).values(next_try_at=at)
            )
    _wake_locked(conn, run)
    return "woken"


def _waiters():
    from sqlalchemy import text

    # Một nguồn đọc cho thứ tự probe và lượt quét hồi phục.
    return text("""
        SELECT s.project_id, s.request_id, s.id AS run_id, s.not_before,
               l.waiting_since, l.pinned_cli, l.pinned_account_id, r.agent_version, r.status AS request_status
        FROM stage_run s
        JOIN request r ON r.project_id = s.project_id AND r.id = s.request_id
        LEFT JOIN logical_step_account l ON l.project_id = s.project_id AND l.request_id = s.request_id
          AND l.step_index = s.step_index AND l.stage_id = s.stage_id
          AND l.plan_version = (
            SELECT max(n.plan_version) FROM logical_step_account n
            WHERE n.project_id = l.project_id AND n.request_id = l.request_id AND n.step_index = l.step_index
          )
        WHERE s.status = 'queued' AND s.reason IN ('quota', 'busy') AND NOT r.draft
          AND (r.status IN ('planning', 'running') OR (
            r.status = 'merged' AND r.merge->>'state' = 'merged'
            AND r.merge->>'verification' = 'verified'
            AND jsonb_typeof(r.merge->'receipt') = 'object' AND r.merge->'receipt' <> '{}'::jsonb
          ))
          AND NOT EXISTS (SELECT 1 FROM service_state WHERE paused)
          AND (:future = true OR l.waiting_since IS NOT NULL)
          AND (CAST(:cli AS text) IS NULL OR l.pinned_cli = :cli)
          AND (:future = false OR s.not_before > clock_timestamp())
          AND (:future = true OR coalesce(s.not_before, :due, l.waiting_since) > :cutoff)
        ORDER BY coalesce(l.waiting_since, s.queued_at), s.project_id, s.request_id, s.id
        LIMIT :limit
    """)


def older_waiter(conn, request, run, cli, account_id, now):
    since = (
        conn.scalar(
            select(t.logical_step_account.c.waiting_since)
            .where(
                t.logical_step_account.c.project_id == request.project_id,
                t.logical_step_account.c.request_id == request.id,
                t.logical_step_account.c.step_index == run.step_index,
                t.logical_step_account.c.stage_id == run.stage_id,
            )
            .order_by(t.logical_step_account.c.plan_version.desc())
            .limit(1)
        )
        or now
    )
    due = conn.scalar(select(t.runtime_account.c.next_try_at).where(t.runtime_account.c.id == account_id))
    candidates = conn.execute(
        _waiters(),
        dict(
            cli=cli,
            future=False,
            due=due,
            cutoff=now - timedelta(minutes=2),
            limit=1,
        ),
    ).all()
    for candidate in candidates:
        if (candidate.project_id, candidate.request_id) == (request.project_id, request.id):
            continue
        if (candidate.waiting_since, candidate.project_id, candidate.request_id) < (
            since,
            request.project_id,
            request.id,
        ):
            return candidate
    return None


def wake_ready(engine, registry: Registry, policy, *, limit=50, resolver=None, policy_resolver=None) -> int:
    import logging

    from sqlalchemy import func

    from aegisflow.orchestration.agent_runtime import prepare_registry
    from aegisflow.orchestration.claim_route import preview
    from aegisflow.orchestration.selector import Wait

    with engine.connect() as conn:
        candidates = conn.execute(
            _waiters(),
            dict(
                cli=None,
                future=True,
                due=None,
                cutoff=None,
                limit=None,
            ),
        ).all()
    count = 0
    processed = 0
    for candidate in candidates:
        try:
            if processed >= limit:
                break
            prepared = prepare_registry(
                engine,
                candidate.project_id,
                candidate.request_id,
                registry,
                resolver,
                observed=(candidate.agent_version, candidate.request_status),
            )
            if prepared is None:
                continue
            pin, selected = prepared
            selected_policy = policy_resolver(pin) if policy_resolver else policy
            processed += 1
            with engine.begin() as conn:
                request = conn.execute(
                    select(t.request)
                    .where(
                        t.request.c.project_id == candidate.project_id,
                        t.request.c.id == candidate.request_id,
                    )
                    .with_for_update()
                ).one()
                if request.agent_version != pin:
                    continue
                run = conn.execute(
                    select(t.stage_run).where(
                        t.stage_run.c.project_id == candidate.project_id,
                        t.stage_run.c.id == candidate.run_id,
                    )
                ).one()
                at = conn.scalar(select(func.clock_timestamp()))
                woken = False
                if not isinstance(preview(conn, selected, selected_policy, request, run, at), Wait):
                    woken = wake(conn, candidate.project_id, candidate.request_id, candidate.run_id, now=at)
            count += woken
        except Exception as error:
            logging.getLogger(__name__).warning("quota_wake %s", type(error).__name__)
    return count
