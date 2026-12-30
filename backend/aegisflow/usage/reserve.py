"""Giữ chỗ và đối soát token trong giao dịch của bên gọi."""

from datetime import datetime
from uuid import uuid4

from sqlalchemy import Connection, func, insert, select, update

from aegisflow.contracts.usage import UsageRecord
from aegisflow.db import tables as t
from aegisflow.events import append_event
from aegisflow.usage.alerts import _alerts
from aegisflow.usage.funds import (
    Fund,
    FundsChanged,
    Refused,
    Reservation,
    Settlement,
    account,
    day_fund,
    known_tokens,
    links_of,
    lock_rows,
    locked_call,
    positive,
    prepare_usage,
    room,
    time_of,
)
from aegisflow.usage.policy import BudgetPolicy, day_of
from aegisflow.usage.policy_rows import active_policy, policy_lock


def _event(conn, row, kind, *, actor=None, **numbers):
    append_event(conn, row.project_id, kind, {"callId": row.id, **numbers}, actor_id=actor)


def _save(conn, row, **values) -> Reservation:
    saved = conn.execute(
        update(t.reservation)
        .where(t.reservation.c.project_id == row.project_id, t.reservation.c.id == row.id)
        .values(**values)
        .returning(t.reservation)
    ).one()
    return Reservation.model_validate(saved._mapping)


def reserve(
    conn: Connection,
    call_id: str,
    funds: tuple[Fund, ...],
    tokens: int,
    *,
    project_id: str,
    request_id: str | None = None,
    attempt_id: str | None = None,
    parent_id: str | None = None,
    now: datetime | None = None,
    alert_percent: int | None = None,
    defaults: BudgetPolicy | None = None,
) -> Reservation | Refused:
    positive(tokens)
    if not funds or any(f.project_id not in (None, project_id) for f in funds):
        raise ValueError("invalid funds")
    before = links_of(conn, project_id, call_id)
    if before:
        return locked_call(conn, project_id, call_id, before=before)[0]
    funds = lock_rows(conn, funds)
    existing = conn.execute(
        select(t.reservation)
        .where(t.reservation.c.project_id == project_id, t.reservation.c.id == call_id)
        .with_for_update()
    ).one_or_none()
    if existing is not None:
        if {r.fund_id for r in links_of(conn, project_id, call_id)} != {f.id for f in funds}:
            raise FundsChanged("reservation funds changed")
        return Reservation.model_validate(existing._mapping)
    if parent_id is not None:
        parent_links = links_of(conn, project_id, parent_id)
        if not parent_links or {r.fund_id for r in parent_links} != {f.id for f in funds}:
            raise ValueError("invalid parent funds")
    if refused := room(funds, tokens):
        return refused
    row = conn.execute(
        insert(t.reservation)
        .values(
            project_id=project_id,
            id=call_id,
            request_id=request_id,
            attempt_id=attempt_id,
            parent_id=parent_id,
            status="held",
            reserved_tokens=tokens,
            created_at=time_of(conn, now),
        )
        .returning(t.reservation)
    ).one()
    reservation = Reservation.model_validate(row._mapping)
    for fund in funds:
        conn.execute(
            insert(t.reservation_fund).values(
                project_id=project_id, reservation_id=call_id, fund_id=fund.id, held_tokens=0, spent_tokens=0
            )
        )
    account(conn, funds, links_of(conn, project_id, call_id), 0, tokens)
    _alerts(conn, funds, alert_percent, now, defaults)
    _event(conn, reservation, "budget.reserved", reserved=tokens)
    return reservation


def _finish(
    conn,
    row,
    funds,
    links,
    spent,
    status,
    at,
    *,
    actor=None,
    kind="budget.settled",
    alert_percent=None,
    defaults=None,
):
    held = 0 if status == "settled" else max(row.reserved_tokens - spent, 0)
    old_held = max(r.held_tokens for r in links)
    released = max(old_held - max(spent - row.spent_tokens, 0), 0) if status == "settled" else 0
    account(conn, funds, links, spent, held)
    values = dict(spent_tokens=spent, status=status)
    if status == "pending" and row.pending_since is None:
        values["pending_since"] = at
    if status == "settled":
        values["settled_at"] = at
    _save(conn, row, **values)
    result = Settlement(
        spent=spent, released=released, over=max(spent - row.reserved_tokens, 0), status=status
    )
    _alerts(conn, funds, alert_percent, at, defaults)
    _event(conn, row, kind, actor=actor, spent=result.spent, released=result.released, over=result.over)
    return result


def settle(
    conn: Connection,
    project_id: str,
    call_id: str,
    records: tuple[UsageRecord, ...],
    *,
    final: bool,
    now: datetime | None = None,
    alert_percent: int | None = None,
    defaults: BudgetPolicy | None = None,
) -> Settlement:
    row, funds, links = locked_call(conn, project_id, call_id)
    at = time_of(conn, now)
    known, new = prepare_usage(conn, row, records)
    for record in new:
        conn.execute(
            insert(t.usage_record).values(
                project_id=project_id,
                id=uuid4().hex,
                attempt_id=row.attempt_id or record.attempt_id,
                provider=record.provider,
                source_namespace=record.source_namespace,
                provider_call_id=record.provider_call_id,
                adapter_namespace=record.adapter_namespace,
                adapter_call_key=record.adapter_call_key,
                reservation_id=call_id,
                payload=record.model_dump(mode="json"),
            )
        )
    if row.status == "settled":
        if new:
            _event(conn, row, "usage.needs_review", spent=row.spent_tokens, records=len(new))
        return Settlement(
            spent=row.spent_tokens,
            released=0,
            over=max(row.spent_tokens - row.reserved_tokens, 0),
            status="settled",
        )
    records_all = (*known, *new)
    spent = sum(known_tokens(r) for r in records_all)
    status = (
        ("settled" if records_all and all(r.tokens_total is not None for r in records_all) else "pending")
        if final
        else row.status
    )
    return _finish(conn, row, funds, links, spent, status, at, alert_percent=alert_percent, defaults=defaults)


def extend(
    conn: Connection,
    project_id: str,
    call_id: str,
    more: int,
    *,
    now: datetime | None = None,
    alert_percent: int | None = None,
    defaults: BudgetPolicy | None = None,
) -> Reservation | Refused:
    positive(more)
    row, funds, links = locked_call(conn, project_id, call_id)
    if row.status == "settled":
        raise ValueError("reservation is settled")
    active = {r.fund_id for r in links if r.held_tokens > 0}
    if not active:
        for scope in {f.scope for f in funds}:
            active.add(max((f for f in funds if f.scope == scope), key=lambda f: f.period or "").id)
    if refused := room(tuple(f for f in funds if f.id in active), more):
        return refused
    row = _save(conn, row, reserved_tokens=row.reserved_tokens + more)
    account(conn, funds, links, row.spent_tokens, max(row.reserved_tokens - row.spent_tokens, 0))
    _alerts(conn, funds, alert_percent, now, defaults)
    _event(conn, row, "budget.reserved", reserved=row.reserved_tokens)
    return row


def mark_unknown(conn: Connection, project_id: str, call_id: str, *, now: datetime | None = None):
    row, _, _ = locked_call(conn, project_id, call_id)
    if row.status != "held":
        return row
    row = _save(conn, row, status="pending", pending_since=row.pending_since or time_of(conn, now))
    _event(
        conn,
        row,
        "budget.unknown",
        spent=row.spent_tokens,
        held=max(row.reserved_tokens - row.spent_tokens, 0),
    )
    return row


def release(
    conn: Connection,
    project_id: str,
    call_id: str,
    *,
    now: datetime | None = None,
    defaults: BudgetPolicy | None = None,
) -> None:
    """Trả lại khoản giữ khi có bằng chứng không dùng token."""
    row, funds, links = locked_call(conn, project_id, call_id)
    if row.status == "held" and not row.spent_tokens:
        _finish(conn, row, funds, links, 0, "settled", time_of(conn, now), defaults=defaults)


def resolve(
    conn: Connection,
    project_id: str,
    call_id: str,
    actual_tokens: int | None,
    *,
    actor_id: str,
    now: datetime | None = None,
    alert_percent: int | None = None,
    defaults: BudgetPolicy | None = None,
) -> Settlement:
    if actual_tokens is not None and (type(actual_tokens) is not int or actual_tokens < 0):
        raise ValueError("invalid actual tokens")
    row, funds, links = locked_call(conn, project_id, call_id)
    if row.status != "pending":
        raise ValueError("reservation is not pending")
    spent = actual_tokens if actual_tokens is not None else max(row.reserved_tokens, row.spent_tokens)
    return _finish(
        conn,
        row,
        funds,
        links,
        spent,
        "settled",
        time_of(conn, now),
        actor=actor_id,
        kind="budget.resolved",
        alert_percent=alert_percent,
        defaults=defaults,
    )


def roll_over(
    conn: Connection,
    project_id: str,
    call_id: str,
    *,
    defaults: BudgetPolicy,
    now: datetime | None = None,
    alert_percent: int | None = None,
) -> Reservation | Refused:
    policy_lock(conn)
    policy = active_policy(conn, defaults, project_id)
    created = conn.scalar(
        select(t.reservation.c.created_at).where(
            t.reservation.c.project_id == project_id, t.reservation.c.id == call_id
        )
    )
    changed = (
        created is not None
        and conn.scalar(
            select(t.audit_log.c.id)
            .where(
                t.audit_log.c.action == "settings.changed",
                t.audit_log.c.detail["key"].astext == "timezone",
                t.audit_log.c.at >= created,
                func.coalesce(t.audit_log.c.detail["old"].astext, defaults.timezone).is_distinct_from(
                    func.coalesce(t.audit_log.c.detail["new"].astext, defaults.timezone)
                ),
            )
            .limit(1)
        )
        is not None
    )
    if changed:
        return locked_call(conn, project_id, call_id)[0]
    day = day_of(policy, time_of(conn, now))
    extra = (day_fund(None, day, policy), day_fund(project_id, day, policy))
    with conn.begin_nested() as savepoint:
        row, funds, links = locked_call(conn, project_id, call_id, extra)
        existing = {r.fund_id for r in links}
        newest = max(f.period for f in funds if f.id in existing and f.period is not None)
        if row.status == "settled" or newest >= day:
            savepoint.rollback()
            return row
        held = max(r.held_tokens for r in links)
        targets = tuple(f for f in funds if f.period == day)
        if refused := room(targets, held):
            savepoint.rollback()
            return refused
        for f in targets:
            if f.id not in existing:
                conn.execute(
                    insert(t.reservation_fund).values(
                        project_id=project_id,
                        reservation_id=call_id,
                        fund_id=f.id,
                        held_tokens=0,
                        spent_tokens=0,
                    )
                )
        account(conn, funds, links_of(conn, project_id, call_id), row.spent_tokens, held)
        _alerts(conn, funds, alert_percent, now, defaults)
        return row
