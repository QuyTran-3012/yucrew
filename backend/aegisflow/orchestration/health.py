"""Theo dõi worker và sự cố hàng đợi."""

from datetime import datetime, timedelta
from typing import Literal
from uuid import uuid4

from sqlalchemy import Connection, and_, func, select, true, update
from sqlalchemy.dialects.postgresql import insert

from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t
from aegisflow.events import append_event
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.usage.policy import BudgetPolicy, day_of
from aegisflow.usage.policy_rows import active_policy

_DEFAULT_BUDGET = BudgetPolicy()


class Health(Contract):
    database: Literal["ok"] = "ok"
    worker: Literal["ok", "lost", "never"]
    last_seen_at: datetime | None
    unclaimed: int
    service_paused: bool
    pending_operations: int


def _time(conn: Connection, now: datetime | None) -> datetime:
    return now if now is not None else conn.execute(select(func.clock_timestamp())).scalar_one()


def beat(conn: Connection, worker_id: str, now: datetime | None = None) -> None:
    instant = _time(conn, now)
    stmt = insert(t.worker_heartbeat).values(worker_id=worker_id, started_at=instant, seen_at=instant)
    conn.execute(
        stmt.on_conflict_do_update(
            index_elements=[t.worker_heartbeat.c.worker_id], set_={"seen_at": instant, "stopped_at": None}
        )
    )


def stop(conn: Connection, worker_id: str, now: datetime | None = None) -> None:
    conn.execute(
        update(t.worker_heartbeat)
        .where(t.worker_heartbeat.c.worker_id == worker_id)
        .values(stopped_at=_time(conn, now))
    )


def _overdue(conn: Connection, policy: EnginePolicy, now: datetime):
    return conn.execute(
        select(t.stage_run.c.id, t.stage_run.c.project_id)
        .join(
            t.request,
            and_(
                t.request.c.project_id == t.stage_run.c.project_id, t.request.c.id == t.stage_run.c.request_id
            ),
        )
        .where(
            t.stage_run.c.status == "queued",
            t.request.c.status.in_(("planning", "running")),
            func.greatest(
                t.stage_run.c.queued_at, func.coalesce(t.stage_run.c.not_before, t.stage_run.c.queued_at)
            )
            < now - timedelta(seconds=policy.unclaimed_s),
        )
    ).all()


def readiness(conn: Connection, *, policy: EnginePolicy, now: datetime | None = None) -> Health:
    instant = _time(conn, now)
    workers = conn.execute(select(t.worker_heartbeat.c.seen_at, t.worker_heartbeat.c.stopped_at)).all()
    cutoff = instant - timedelta(seconds=policy.worker_lost_s)
    worker = (
        "never"
        if not workers
        else "ok"
        if any((row.stopped_at or row.seen_at) >= cutoff for row in workers)
        else "lost"
    )
    return Health(
        worker=worker,
        last_seen_at=max((row.seen_at for row in workers), default=None),
        unclaimed=len(_overdue(conn, policy, instant)),
        service_paused=bool(conn.scalar(select(t.service_state.c.paused))),
        pending_operations=conn.scalar(
            select(func.count())
            .select_from(t.external_operation)
            .where(t.external_operation.c.status.in_(("intended", "unknown")))
        )
        or 0,
    )


def sweep_incidents(
    conn: Connection,
    *,
    policy: EnginePolicy,
    budget: BudgetPolicy = _DEFAULT_BUDGET,
    now: datetime | None = None,
    disk_low: bool = False,
) -> tuple[int, int]:
    """Mở sự cố mới, đóng sự cố đã hết nguyên nhân. Chạy lại bao nhiêu lần cũng như một."""
    conn.execute(select(func.pg_advisory_xact_lock(70410010)))
    budget = active_policy(conn, budget, None)
    instant = _time(conn, now)
    health = readiness(conn, policy=policy, now=instant)
    runs = {row.id: row.project_id for row in _overdue(conn, policy, instant)}
    desired = {("unclaimed_run", run) for run in runs}
    pending = conn.execute(
        select(t.reservation.c.project_id, t.reservation.c.id).where(
            t.reservation.c.status == "pending",
            t.reservation.c.pending_since < instant - timedelta(hours=budget.pending_incident_hours),
        )
    )
    desired.update(("usage_pending", f"{row.project_id}:{row.id}") for row in pending)
    pending_ask = conn.scalars(
        select(t.ask_call.c.id).where(
            t.ask_call.c.status == "pending",
            t.ask_call.c.pending_since < instant - timedelta(hours=budget.pending_incident_hours),
        )
    )
    desired.update(("usage_pending", f"ask:{call_id}") for call_id in pending_ask)
    day = day_of(budget, instant)
    global_fund = conn.execute(
        select(t.budget_fund).where(t.budget_fund.c.scope == "global_day", t.budget_fund.c.period == day)
    ).one_or_none()
    if (
        global_fund is not None
        and global_fund.limit_tokens is not None
        and (global_fund.spent_tokens + global_fund.held_tokens) * 100
        >= global_fund.limit_tokens * budget.alert_percent
    ):
        desired.add(("budget_global", day))
    if disk_low:
        desired.add(("disk_low", "disk"))
    if health.worker == "lost":
        desired.add(("worker_lost", "worker"))
    # Chỉ tra attempt của request đang bị chặn, không đọc cả bảng attempt ở mỗi lượt quét.
    latest_attempt = (
        select(t.attempt.c.cli)
        .where(
            t.attempt.c.project_id == t.request.c.project_id,
            t.attempt.c.request_id == t.request.c.id,
            t.attempt.c.cli.is_not(None),
        )
        .order_by(t.attempt.c.started_at.desc(), t.attempt.c.generation.desc())
        .limit(1)
        .lateral()
    )
    cli_requests = conn.execute(
        select(t.request.c.blocked_reason, latest_attempt.c.cli)
        .join(latest_attempt, true())
        .where(t.request.c.status == "blocked", t.request.c.blocked_reason == "auth")
        .distinct()
    )
    desired.update((f"cli_{row.blocked_reason}", row.cli) for row in cli_requests)
    account = t.runtime_account
    for row in conn.execute(
        select(account.c.provider)
        .where(
            account.c.provider.in_(("anthropic", "openai")),
            account.c.status == "active",
            account.c.enabled.is_(True),
            account.c.needs_signin_at.is_(None),
        )
        .group_by(account.c.provider)
        .having(func.count() == func.count(account.c.quota_exhausted_at))
    ):
        desired.add(("cli_quota", "claude" if row.provider == "anthropic" else "codex"))
    existing = {
        (row.kind, row.subject): row.id
        for row in conn.execute(
            select(t.incident.c.id, t.incident.c.kind, t.incident.c.subject).where(
                t.incident.c.closed_at.is_(None),
                t.incident.c.kind.in_(
                    (
                        "worker_lost",
                        "unclaimed_run",
                        "usage_pending",
                        "budget_global",
                        "disk_low",
                        "cli_quota",
                        "cli_auth",
                    )
                ),
            )
        )
    }
    opened, closed = desired - existing.keys(), existing.keys() - desired
    events = []
    for kind, subject in sorted(opened):
        conn.execute(insert(t.incident).values(id=uuid4().hex, kind=kind, subject=subject, opened_at=instant))
        if kind == "unclaimed_run":
            events.append((runs[subject], "incident.opened", kind, subject))
    for kind, subject in sorted(closed):
        conn.execute(
            update(t.incident).where(t.incident.c.id == existing[(kind, subject)]).values(closed_at=instant)
        )
        if kind == "unclaimed_run":
            project = conn.scalar(
                select(t.stage_run.c.project_id).where(t.stage_run.c.id == subject).limit(1)
            )
            if project is not None:
                events.append((project, "incident.closed", kind, subject))
    for project, event_type, kind, subject in sorted(events):
        payload = {"actor": "worker", "at": instant.isoformat(), "kind": kind, "runId": subject}
        append_event(conn, project, event_type, payload, actor_id=None)
    return len(opened), len(closed)
