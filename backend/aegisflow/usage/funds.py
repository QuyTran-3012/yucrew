"""Tạo, khóa quỹ và phân bổ số dư theo thứ tự cố định."""

import json
from datetime import datetime
from typing import Literal

from sqlalchemy import Connection, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from aegisflow.contracts.base import Contract, Counter, Id
from aegisflow.contracts.usage import UsageConflict, UsageRecord, dedupe_usage
from aegisflow.db import tables as t
from aegisflow.usage.policy import BudgetPolicy, Positive, day_of
from aegisflow.usage.policy_rows import active_policy, policy_lock

SCOPES = ("global_day", "project_day", "ask_day", "ask_question", "request", "task", "stage")


class CallScope(Contract):
    project_id: Id
    request_id: Id | None = None
    request_limit: Positive | None = None
    task_id: Id | None = None
    call_key: Id | None = None
    call_limit: Positive | None = None


class Fund(Contract):
    id: str
    scope: Literal["global_day", "project_day", "ask_day", "ask_question", "request", "task", "stage"]
    project_id: str | None
    scope_key: str
    period: str | None
    limit_tokens: int | None
    spent_tokens: int = 0
    held_tokens: int = 0


class Reservation(Contract):
    project_id: str
    id: str
    request_id: str | None
    attempt_id: str | None
    parent_id: str | None
    status: Literal["held", "pending", "settled"]
    reserved_tokens: int
    spent_tokens: int
    pending_since: datetime | None
    settled_at: datetime | None
    created_at: datetime


class Refused(Contract):
    scope: str
    available: int


class Settlement(Contract):
    spent: Counter
    released: Counter
    over: Counter
    status: Literal["held", "pending", "settled"]


class FundsChanged(RuntimeError):
    """Tập quỹ đổi trong lúc chờ khóa; bên gọi thử lại cả giao dịch."""


def fund_id(project_id: str | None, key: str) -> str:
    return ("g:" if project_id is None else f"p:{len(project_id)}:{project_id}:") + key


def day_fund(project: str | None, day: str, policy: BudgetPolicy) -> Fund:
    scope = "global_day" if project is None else "project_day"
    return make_fund(
        scope, project, scope, day, policy.global_day_tokens if project is None else policy.project_day_tokens
    )


def make_fund(scope, project, key, period, limit) -> Fund:
    return Fund(
        id=fund_id(project, json.dumps((scope, key, period), separators=(",", ":"))),
        scope=scope,
        project_id=project,
        scope_key=key,
        period=period,
        limit_tokens=limit,
    )


def ordered(funds):
    return sorted(
        funds, key=lambda f: (SCOPES.index(f.scope), f.project_id or "", f.scope_key, f.period or "", f.id)
    )


def lock_rows(conn: Connection, funds, *, create=False) -> tuple[Fund, ...]:
    result = []
    for f in ordered(funds):
        if create:
            conn.execute(insert(t.budget_fund).values(**f.model_dump()).on_conflict_do_nothing())
        row = conn.execute(select(t.budget_fund).where(t.budget_fund.c.id == f.id).with_for_update()).one()
        result.append(Fund.model_validate({k: row._mapping[k] for k in Fund.model_fields}))
    return tuple(result)


def time_of(conn: Connection, now: datetime | None) -> datetime:
    return now if now is not None else conn.execute(select(func.clock_timestamp())).scalar_one()


def lock_funds(
    conn: Connection, scope: CallScope, *, defaults: BudgetPolicy, now: datetime | None = None
) -> tuple[Fund, ...]:
    policy_lock(conn)
    policy = active_policy(conn, defaults, scope.project_id)
    day = day_of(policy, time_of(conn, now))
    funds = [day_fund(None, day, policy), day_fund(scope.project_id, day, policy)]
    for kind, key, limit in (
        ("request", scope.request_id, scope.request_limit),
        ("task", scope.task_id, None),
        ("stage", scope.call_key, scope.call_limit),
    ):
        if key is not None:
            funds.append(make_fund(kind, scope.project_id, key, None, limit))
    return lock_rows(conn, funds, create=True)


def links_of(conn: Connection, project: str, call: str):
    return conn.execute(
        select(t.reservation_fund).where(
            t.reservation_fund.c.project_id == project, t.reservation_fund.c.reservation_id == call
        )
    ).all()


def locked_call(conn: Connection, project: str, call: str, extra=(), *, before=None):
    before = links_of(conn, project, call) if before is None else before
    if not before:
        raise LookupError("reservation not found")
    rows = conn.execute(
        select(t.budget_fund).where(t.budget_fund.c.id.in_([r.fund_id for r in before]))
    ).all()
    existing = {r.id: Fund.model_validate({k: r._mapping[k] for k in Fund.model_fields}) for r in rows}
    funds = lock_rows(conn, (existing | {f.id: f for f in extra}).values(), create=bool(extra))
    row = conn.execute(
        select(t.reservation)
        .where(t.reservation.c.project_id == project, t.reservation.c.id == call)
        .with_for_update()
    ).one_or_none()
    after = links_of(conn, project, call)
    if {r.fund_id for r in before} != {r.fund_id for r in after}:
        raise FundsChanged("reservation funds changed")
    if row is None:
        raise LookupError("reservation not found")
    return Reservation.model_validate(row._mapping), funds, after


def room(funds, tokens: int) -> Refused | None:
    for f in ordered(funds):
        if f.limit_tokens is not None:
            available = f.limit_tokens - f.spent_tokens - f.held_tokens
            if tokens > available:
                return Refused(scope=f.scope, available=available)
    return None


def positive(tokens: int) -> None:
    if type(tokens) is not int or tokens <= 0:
        raise ValueError("positive tokens required")


def account(conn: Connection, funds, links, spent: int, held: int) -> None:
    """Ghi chênh lệch; sửa giảm lấy ngày mới nhất trước."""
    by_id = {f.id: f for f in funds}
    groups = {}
    for link in links:
        f = by_id[link.fund_id]
        groups.setdefault(f.scope, []).append(link)
    for group in groups.values():
        group.sort(key=lambda r: by_id[r.fund_id].period or "", reverse=True)
        delta = spent - sum(r.spent_tokens for r in group)
        for i, link in enumerate(group):
            change = delta if delta >= 0 and i == 0 else -min(link.spent_tokens, -delta) if delta < 0 else 0
            delta -= change
            new_held = held if i == 0 else 0
            conn.execute(
                update(t.budget_fund)
                .where(t.budget_fund.c.id == link.fund_id)
                .values(
                    spent_tokens=t.budget_fund.c.spent_tokens + change,
                    held_tokens=t.budget_fund.c.held_tokens + new_held - link.held_tokens,
                )
            )
            conn.execute(
                update(t.reservation_fund)
                .where(
                    t.reservation_fund.c.project_id == link.project_id,
                    t.reservation_fund.c.reservation_id == link.reservation_id,
                    t.reservation_fund.c.fund_id == link.fund_id,
                )
                .values(spent_tokens=link.spent_tokens + change, held_tokens=new_held)
            )


def usage_keys(record):
    keys = set()
    if record.provider_call_id and record.source_namespace:
        keys.add(("provider", record.provider, record.source_namespace, record.provider_call_id))
    if record.adapter_namespace and record.adapter_call_key:
        keys.add(("adapter", record.adapter_namespace, record.adapter_call_key))
    return keys


def unique_usage(records):
    records = tuple(records)
    dedupe_usage(records)
    # Kiểm cả định danh adapter khi receipt đồng thời có ID provider.
    dedupe_usage(
        tuple(
            r.model_copy(update={"provider_call_id": None, "source_namespace": None})
            for r in records
            if r.adapter_namespace and r.adapter_call_key
        )
    )
    seen, result = set(), []
    for record in records:
        keys = usage_keys(record)
        if not keys & seen:
            result.append(record)
        seen.update(keys)
    return result


def known_tokens(record: UsageRecord) -> int:
    input_ = record.input_total
    if input_ is None:
        input_ = sum(
            v for v in (record.input_uncached, record.cache_read, record.cache_write) if v is not None
        )
    output = record.output_total if record.output_total is not None else record.reasoning_output
    return input_ + (output if output is not None else 0)


def prepare_usage(conn, row, records):
    try:
        incoming = unique_usage(records)
        predicates = [
            (t.usage_record.c.project_id == row.project_id) & (t.usage_record.c.reservation_id == row.id)
        ]
        for record in incoming:
            if record.provider_call_id and record.source_namespace:
                predicates.append(
                    (t.usage_record.c.provider == record.provider)
                    & (t.usage_record.c.source_namespace == record.source_namespace)
                    & (t.usage_record.c.provider_call_id == record.provider_call_id)
                )
            if record.adapter_call_key and record.adapter_namespace:
                predicates.append(
                    (t.usage_record.c.adapter_namespace == record.adapter_namespace)
                    & (t.usage_record.c.adapter_call_key == record.adapter_call_key)
                )
        stored = conn.execute(select(t.usage_record).where(or_(*predicates))).all()
        parsed = [(r, UsageRecord.model_validate(r.payload)) for r in stored]
        known = [
            record for r, record in parsed if r.project_id == row.project_id and r.reservation_id == row.id
        ]
        new = []
        for record in incoming:
            if record.project_id not in (None, row.project_id):
                raise UsageConflict("usage conflict")
            if row.attempt_id is not None and record.attempt_id not in (None, row.attempt_id):
                raise UsageConflict("usage conflict")
            matches = [(r, old) for r, old in parsed if usage_keys(old) & usage_keys(record)]
            for match, old in matches:
                if match.project_id != row.project_id or match.reservation_id != row.id:
                    raise UsageConflict("usage conflict")
                if len(unique_usage((old, record))) != 1:
                    raise UsageConflict("usage conflict")
            if not matches:
                new.append(record)
        unique_usage((*known, *incoming))
    except UsageConflict:
        raise UsageConflict("usage conflict") from None
    if any(row.attempt_id is None and record.attempt_id is None for record in new):
        raise ValueError("usage requires an attempt")
    return known, new
