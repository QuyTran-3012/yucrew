"""Giữ chỗ và đối soát lượt Ask Manager, không giữ nội dung chat."""

from datetime import datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, func, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from aegisflow.ask_manager.sources import Source
from aegisflow.contracts.base import Contract
from aegisflow.contracts.usage import UsageConflict, UsageRecord
from aegisflow.db import tables as t
from aegisflow.usage.alerts import _alerts
from aegisflow.usage.funds import (
    Fund,
    Refused,
    Settlement,
    day_fund,
    known_tokens,
    lock_rows,
    make_fund,
    positive,
    room,
    time_of,
    usage_keys,
)
from aegisflow.usage.policy import BudgetPolicy, Positive, day_of
from aegisflow.usage.policy_rows import active_policies, policy_lock

DAY_TOKENS = 200_000
QUESTION_TOKENS = 20_000
CALLS = 6


class Limits(Contract):
    day_tokens: Positive = DAY_TOKENS
    question_tokens: Positive = QUESTION_TOKENS
    calls: Positive = CALLS


DEFAULT_LIMITS = Limits()


class Held(Contract):
    id: str
    question_id: str
    number: int
    generation: int
    status: Literal["held", "pending", "settled"]
    send_state: Literal["prepared", "sent", "answered", "unknown"]
    reserved_tokens: int
    spent_tokens: int
    deadline_at: datetime


def _held(row) -> Held:
    return Held.model_validate({k: row._mapping[k] for k in Held.model_fields})


def _row(conn, call_id):
    return conn.execute(select(t.ask_call).where(t.ask_call.c.id == call_id).with_for_update()).one()


def _locked(conn, call_id):
    links = conn.execute(select(t.ask_call_fund).where(t.ask_call_fund.c.call_id == call_id)).all()
    if not links:
        raise LookupError("call not found")
    rows = conn.execute(select(t.budget_fund).where(t.budget_fund.c.id.in_([r.fund_id for r in links]))).all()
    funds = lock_rows(
        conn, tuple(Fund.model_validate({k: r._mapping[k] for k in Fund.model_fields}) for r in rows)
    )
    row = _row(conn, call_id)
    links = conn.execute(select(t.ask_call_fund).where(t.ask_call_fund.c.call_id == call_id)).all()
    return row, funds, links


def _alerts_for(conn, funds, at, defaults):
    projects = tuple(f.project_id for f in funds if f.scope == "project_day")
    policies = active_policies(conn, defaults, projects) if projects else {}
    for percent in sorted({p.alert_percent for p in policies.values()}):
        group = tuple(
            f for f in funds if f.project_id in policies and policies[f.project_id].alert_percent == percent
        )
        _alerts(conn, group, percent, at, defaults)


def hold(
    conn: Connection,
    *,
    call_id: str,
    question_id: str,
    actor_id: str,
    number: int,
    generation: int,
    account_id: str,
    provider: str,
    model: str,
    tier: Literal["cheap", "strong"],
    tokens: int,
    seconds: int,
    project_ids: tuple[str, ...],
    sources: tuple[Source, ...],
    defaults: BudgetPolicy,
    limits: Limits = DEFAULT_LIMITS,
    now: datetime | None = None,
    count_released: bool = True,
) -> Held | Refused:
    positive(tokens)
    positive(seconds)
    positive(number)
    if type(generation) is not int or generation < 0:
        raise ValueError("invalid generation")
    if any(s.project_id is not None and s.project_id not in project_ids for s in sources):
        raise ValueError("invalid source scope")
    if conn.scalar(select(t.ask_call.c.id).where(t.ask_call.c.id == call_id)) is not None:
        return _held(_locked(conn, call_id)[0])
    policy_lock(conn)
    policies = active_policies(conn, defaults, (None, *sorted(set(project_ids))))
    policy = policies[None]
    day = day_of(policy, time_of(conn, now))
    targets = (
        day_fund(None, day, policies[None]),
        *(day_fund(p, day, policies[p]) for p in sorted(set(project_ids))),
        make_fund("ask_day", None, "ask_day", day, limits.day_tokens),
        make_fund("ask_question", None, question_id, None, limits.question_tokens),
    )
    with conn.begin_nested() as savepoint:
        funds = lock_rows(conn, targets, create=True)
        at = time_of(conn, now)
        end = datetime.combine(
            at.astimezone(ZoneInfo(policy.timezone)).date() + timedelta(days=1),
            time.min,
            ZoneInfo(policy.timezone),
        )
        refused = room(funds, tokens)
        existing = conn.scalar(select(t.ask_call.c.id).where(t.ask_call.c.id == call_id))
        if existing is not None:
            savepoint.rollback()
            return _held(_locked(conn, call_id)[0])
        if (
            conn.scalar(
                select(t.ask_call.c.id).where(
                    t.ask_call.c.question_id == question_id, t.ask_call.c.number == number
                )
            )
            is not None
        ):
            raise ValueError("call number conflict")
        counted = select(func.count()).select_from(t.ask_call).where(t.ask_call.c.question_id == question_id)
        if not count_released:
            counted = counted.where(
                ~((t.ask_call.c.status == "settled") & (t.ask_call.c.send_state == "prepared"))
            )
        count = conn.execute(counted).scalar_one()
        if (count_released and number > limits.calls) or count >= limits.calls:
            refused = Refused(scope="calls", available=max(limits.calls - count, 0))
        if day_of(policy, at) != day or (end - at).total_seconds() < 15:
            refused = Refused(scope="day_end", available=0)
        if refused:
            savepoint.rollback()
            return refused
        row = conn.execute(
            pg_insert(t.ask_call)
            .values(
                id=call_id,
                question_id=question_id,
                actor_id=actor_id,
                number=number,
                generation=generation,
                account_id=account_id,
                provider=provider,
                model=model,
                tier=tier,
                send_state="prepared",
                status="held",
                reserved_tokens=tokens,
                deadline_at=min(at + timedelta(seconds=seconds), end),
                created_at=at,
            )
            .on_conflict_do_nothing(index_elements=["id"])
            .returning(t.ask_call)
        ).one_or_none()
        if row is None:
            savepoint.rollback()
            return _held(_locked(conn, call_id)[0])
        if project_ids:
            conn.execute(
                insert(t.ask_call_project),
                [dict(call_id=call_id, project_id=p) for p in sorted(set(project_ids))],
            )
        if sources:
            conn.execute(
                insert(t.ask_call_source),
                [dict(call_id=call_id, **s.model_dump()) for s in sorted(set(sources))],
            )
        for f in funds:
            conn.execute(insert(t.ask_call_fund).values(call_id=call_id, fund_id=f.id, held_tokens=tokens))
            conn.execute(
                update(t.budget_fund)
                .where(t.budget_fund.c.id == f.id)
                .values(held_tokens=t.budget_fund.c.held_tokens + tokens)
            )
        _alerts_for(conn, funds, at, defaults)
        return _held(row)


def sent(conn: Connection, call_id: str, generation: int, now: datetime | None = None) -> bool:
    row = _row(conn, call_id)
    at = time_of(conn, now)
    if (
        row.send_state != "prepared"
        or row.status != "held"
        or row.generation != generation
        or at >= row.deadline_at
    ):
        return False
    conn.execute(update(t.ask_call).where(t.ask_call.c.id == call_id).values(send_state="sent", sent_at=at))
    return True


def not_sent(conn: Connection, call_id: str, now: datetime | None = None):
    _locked(conn, call_id)
    conn.execute(
        update(t.ask_call)
        .where(t.ask_call.c.id == call_id, t.ask_call.c.send_state == "sent")
        .values(send_state="prepared", sent_at=None)
    )
    return release(conn, call_id, now=now)


def _finish(conn, row, funds, links, spent, status, at, **values) -> Settlement:
    held = max(row.reserved_tokens - spent, 0) if status == "pending" else 0
    released = (
        max(max(r.held_tokens for r in links) - max(spent - row.spent_tokens, 0), 0)
        if status == "settled"
        else 0
    )
    for link in links:
        conn.execute(
            update(t.budget_fund)
            .where(t.budget_fund.c.id == link.fund_id)
            .values(
                spent_tokens=t.budget_fund.c.spent_tokens + spent - link.spent_tokens,
                held_tokens=t.budget_fund.c.held_tokens + held - link.held_tokens,
            )
        )
        conn.execute(
            update(t.ask_call_fund)
            .where(t.ask_call_fund.c.call_id == row.id, t.ask_call_fund.c.fund_id == link.fund_id)
            .values(spent_tokens=spent, held_tokens=held)
        )
    conn.execute(
        update(t.ask_call)
        .where(t.ask_call.c.id == row.id)
        .values(
            spent_tokens=spent,
            status=status,
            pending_since=row.pending_since or at if status == "pending" else row.pending_since,
            settled_at=at if status == "settled" else None,
            **values,
        )
    )
    _alerts_for(conn, funds, at, BudgetPolicy())
    return Settlement(spent=spent, released=released, over=max(spent - row.reserved_tokens, 0), status=status)


def settle(
    conn: Connection, call_id: str, record: UsageRecord | None, *, now: datetime | None = None
) -> Settlement:
    row, funds, links = _locked(conn, call_id)
    payload = record.model_dump(mode="json") if record else None
    if row.status == "settled":
        if payload != row.usage:
            raise UsageConflict("usage conflict")
        return Settlement(
            spent=row.spent_tokens,
            released=0,
            over=max(row.spent_tokens - row.reserved_tokens, 0),
            status="settled",
        )
    if row.send_state == "prepared":
        raise ValueError("call is not sent")
    if row.usage is not None and row.usage != payload:
        old = UsageRecord.model_validate(row.usage)
        counters = (
            "input_total",
            "input_uncached",
            "cache_read",
            "cache_write",
            "output_total",
            "reasoning_output",
        )
        if (
            record is None
            or not usage_keys(old) & usage_keys(record)
            or any(getattr(old, k) is not None and getattr(old, k) != getattr(record, k) for k in counters)
        ):
            raise UsageConflict("usage conflict")
    if record and (record.provider != row.provider or record.counter_mode != "final"):
        raise UsageConflict("usage conflict")
    spent = known_tokens(record) if record else 0
    status = "settled" if record and record.tokens_total is not None else "pending"
    return _finish(
        conn,
        row,
        funds,
        links,
        spent,
        status,
        time_of(conn, now),
        usage=payload,
        provider_call_id=record.provider_call_id if record else None,
        send_state="answered",
    )


def mark_unknown(conn: Connection, call_id: str, now: datetime | None = None):
    row = _row(conn, call_id)
    if row.send_state == "sent" and row.status != "settled":
        conn.execute(
            update(t.ask_call)
            .where(t.ask_call.c.id == call_id)
            .values(
                send_state="unknown", status="pending", pending_since=row.pending_since or time_of(conn, now)
            )
        )


def release(conn: Connection, call_id: str, now: datetime | None = None):
    row, funds, links = _locked(conn, call_id)
    if row.send_state != "prepared":
        raise ValueError("call is not prepared")
    if row.status != "settled":
        _finish(conn, row, funds, links, 0, "settled", time_of(conn, now))


def resolve(
    conn: Connection,
    call_id: str,
    actual_tokens: int | None,
    *,
    actor_id: str,
    now: datetime | None = None,
    command: dict[str, str] | None = None,
) -> Settlement:
    """`command` là khóa của lệnh, ghi cùng dòng nhật ký để lệnh gửi lại nhận đúng kết quả cũ."""
    if actual_tokens is not None and (type(actual_tokens) is not int or actual_tokens < 0):
        raise ValueError("invalid actual tokens")
    row, funds, links = _locked(conn, call_id)
    if row.status != "pending":
        raise ValueError("call is not pending")
    at = time_of(conn, now)
    spent = actual_tokens if actual_tokens is not None else max(row.reserved_tokens, row.spent_tokens)
    result = _finish(conn, row, funds, links, spent, "settled", at)
    conn.execute(
        insert(t.audit_log).values(
            actor_id=actor_id,
            action="ask.budget_resolved",
            at=at,
            detail={
                "callId": call_id,
                "spent": result.spent,
                "released": result.released,
                "over": result.over,
            }
            | (command or {}),
        )
    )
    return result
