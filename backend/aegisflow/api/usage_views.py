"""Tổng hợp usage và quỹ chỉ đọc."""

from contextlib import nullcontext
from datetime import UTC, date, datetime
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import Connection, DateTime, and_, exists, false, func, literal, or_, select, true, tuple_

from aegisflow.api.decisions import missing
from aegisflow.api.errors import ApiError
from aegisflow.api.security import require_actor, require_project
from aegisflow.api.sessions import Actor
from aegisflow.api.views import View
from aegisflow.context import agent_pins
from aegisflow.contracts.usage import UsageRecord
from aegisflow.db import tables as t
from aegisflow.usage.active import active_seconds
from aegisflow.usage.cost import Tariff, price, total
from aegisflow.usage.policy_rows import active_policy

router = APIRouter()
_PREFIX = "/api/v1/projects/{project_id}"


class SummaryRow(View):
    key: str | None
    label: str | None
    calls: int
    missingCalls: int
    spent: int | None
    input: int | None
    cacheRead: int | None
    cacheWrite: int | None
    output: int | None
    failedTokens: int | None
    repairTokens: int | None
    cost: dict[str, str]
    unpricedCalls: int


class MergedSummary(View):
    requests: int
    tokens: int | None
    perRequest: int | None
    missingCalls: int


class Summary(View):
    merged: MergedSummary
    items: tuple[SummaryRow, ...]
    total: SummaryRow
    timezone: str


class FundView(View):
    scope: str
    key: str
    period: str | None
    limit: int | None
    spent: int
    held: int
    pending: int
    available: int | None


class BudgetTime(View):
    limitMinutes: int | None
    usedMinutes: int


class Budget(View):
    funds: tuple[FundView, ...]
    time: BudgetTime | None


def _date(value: str | None) -> date | None:
    if value is None:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ApiError(422, "invalid_date", "The date is not valid") from None


def _sum(values):
    known = [value for value in values if value is not None]
    return sum(known) if known else None


def _tokens(record):
    if record is None:
        return None
    return _sum((record.input_total, record.output_total))


def _spent(row, record):
    known = _tokens(record)
    return getattr(row, "settled_spent", None) if known is None else known


def _row(key, label, calls, tariffs):
    records = [record for _, record in calls]
    costs = [price(record, tariffs) if record is not None else None for record in records]

    def field(record, name):
        return getattr(record, name) if record is not None else None

    def sum_calls(values):
        values = list(values)
        return _sum(values) if values else 0

    return SummaryRow(
        key=key,
        label=label,
        calls=len(calls),
        missingCalls=sum(record is None or record.total_status != "complete" for record in records),
        spent=sum_calls(
            # Nhà cung cấp không cho số thì lấy số đã chốt khi đối soát.
            _spent(row, record)
            for row, record in calls
        ),
        input=sum_calls(field(record, "input_total") for record in records),
        cacheRead=sum_calls(field(record, "cache_read") for record in records),
        cacheWrite=sum_calls(field(record, "cache_write") for record in records),
        output=sum_calls(field(record, "output_total") for record in records),
        failedTokens=sum_calls(_tokens(record) for row, record in calls if row.error_kind is not None),
        repairTokens=sum_calls(_tokens(record) for row, record in calls if row.run_no > 1),
        cost={
            currency: format(amount, "f")
            for currency, amount in total(cost for cost in costs if cost is not None).items()
        },
        unpricedCalls=sum(cost is None for cost in costs),
    )


def load_calls(
    project_id: str | None,
    http: Request | None,
    actor: Actor | None,
    by: str,
    from_date: str | None = None,
    to: str | None = None,
    *,
    connection: Connection | None = None,
    project_ids: tuple[str, ...] | None = None,
    observed_since: datetime | None = None,
    observed_before: datetime | None = None,
    executor: str | None = None,
    projects_already_checked: bool = False,
    request_keys: tuple[tuple[str, str], ...] | None = None,
    include_settled: bool = False,
    timezone: str | None = None,
):
    a, s, u, r, task = t.attempt, t.stage_run, t.usage_record, t.request, t.task
    joins = a.join(s, and_(s.c.project_id == a.c.project_id, s.c.id == a.c.stage_run_id))
    joins = joins.join(r, and_(r.c.project_id == a.c.project_id, r.c.id == a.c.request_id))
    joins = joins.outerjoin(task, and_(task.c.project_id == s.c.project_id, task.c.id == s.c.task_id))
    joins = joins.join(t.project, t.project.c.id == a.c.project_id)
    joins = joins.outerjoin(u, and_(u.c.project_id == a.c.project_id, u.c.attempt_id == a.c.id))
    has_reservation = exists(
        select(t.reservation.c.id).where(
            t.reservation.c.project_id == a.c.project_id, t.reservation.c.attempt_id == a.c.id
        )
    )
    if connection is None and http is None:
        raise ValueError("connection required")
    if actor is None and not projects_already_checked:
        raise ValueError("actor required")
    if connection is not None:
        context = nullcontext(connection)
    else:
        assert http is not None
        context = http.app.state.engine.connect()
    with context as conn:
        if project_id is not None:
            assert actor is not None
            require_project(actor, project_id, conn)
        elif project_ids is None and (actor is None or actor.kind != "owner"):
            raise missing()
        allowed = (
            ("stage", "task", "request", "model", "day", "cli", "provider")
            if project_id is not None
            else ("project", "cli", "provider", "model", "day")
        )
        if by not in allowed:
            raise ApiError(422, "invalid_group", "The grouping is not valid")
        start, end = _date(from_date), _date(to)
        if start and end and start > end:
            raise ApiError(422, "invalid_date", "The date range is not valid")
        rows = conn.execute(
            select(
                u.c.payload,
                a.c.project_id,
                a.c.cli,
                t.project.c.name.label("project_name"),
                u.c.id.label("record_id"),
                a.c.id.label("attempt_id"),
                a.c.generation,
                a.c.started_at,
                r.c.key.label("request_key"),
                task.c.key.label("task_key"),
                select(t.reservation.c.status)
                .where(
                    t.reservation.c.project_id == a.c.project_id,
                    t.reservation.c.attempt_id == a.c.id,
                    t.reservation.c.parent_id.is_(None),
                )
                .scalar_subquery()
                .label("reservation_status"),
                (
                    select(t.reservation.c.spent_tokens)
                    .where(
                        t.reservation.c.project_id == a.c.project_id,
                        t.reservation.c.attempt_id == a.c.id,
                        t.reservation.c.parent_id.is_(None),
                        t.reservation.c.status == "settled",
                    )
                    .scalar_subquery()
                    if include_settled
                    else literal(None)
                ).label("settled_spent"),
                a.c.error_kind,
                a.c.model,
                a.c.ended_at,
                s.c.run_no,
                s.c.stage_id,
                s.c.task_id,
                r.c.id.label("request_id"),
                r.c.title.label("request_title"),
                task.c.title.label("task_title"),
            )
            .select_from(joins)
            .where(
                a.c.project_id == project_id if project_id is not None else true(),
                tuple_(a.c.project_id, a.c.request_id).in_(request_keys)
                if request_keys is not None
                else true(),
                a.c.project_id.in_(project_ids) if project_ids is not None else true(),
                a.c.executor == executor if executor is not None else true(),
                func.coalesce(u.c.payload["observed_at"].astext.cast(DateTime(timezone=True)), a.c.ended_at)
                < observed_before
                if observed_before is not None
                else true(),
                exists(
                    select(t.project_member.c.project_id).where(
                        t.project_member.c.project_id == a.c.project_id,
                        t.project_member.c.actor_id == actor.id if actor is not None else false(),
                    )
                )
                if project_ids is not None and not projects_already_checked
                else true(),
                # Cùng mốc giờ với phần lọc theo ngày bên dưới, để không nạp cả lịch sử.
                func.coalesce(u.c.payload["observed_at"].astext.cast(DateTime(timezone=True)), a.c.ended_at)
                >= observed_since
                if observed_since is not None
                else true(),
                or_(
                    u.c.id.is_not(None),
                    and_(a.c.ended_at.is_not(None), has_reservation),
                ),
            )
        ).all()
        tariffs = [
            Tariff(
                provider=x.provider,
                model=x.model,
                revision=x.revision,
                effective_from=x.effective_from,
                currency=x.currency,
                **x.prices,
            )
            for x in conn.execute(select(t.tariff))
        ]
    calls = []
    for row in rows:
        record = UsageRecord.model_validate(row.payload) if row.payload is not None else None
        stamp = record.observed_at if record is not None else row.ended_at
        day = (
            stamp.astimezone(
                ZoneInfo(timezone or (http.app.state.budget_policy.timezone if http is not None else "UTC"))
            ).date()
            if stamp
            else None
        )
        if (start and (day is None or day < start)) or (end and (day is None or day > end)):
            continue
        calls.append((row, record))
    return calls, tariffs


def group_key(row, record, by, timezone):
    stamp = (record.observed_at if record is not None else None) or row.ended_at
    day = stamp.astimezone(ZoneInfo(timezone)).date() if stamp else None
    ask = getattr(row, "source", "stage") == "ask_manager"
    return {
        "project": ((row.project_id, row.project_name) if row.project_id else ("ask-manager", "Ask Manager")),
        "cli": (("ask-manager", "Ask Manager") if ask else (row.cli, row.cli)),
        "provider": (
            record.provider if record else getattr(row, "provider", None),
            record.provider if record else getattr(row, "provider", None),
        ),
        "stage": (("ask-manager", "Ask Manager") if ask else (row.stage_id, row.stage_id)),
        "task": (("ask-manager", "Ask Manager") if ask else (row.task_id, row.task_title)),
        "request": (("ask-manager", "Ask Manager") if ask else (row.request_id, row.request_title)),
        "model": (record.model if record else row.model, record.model if record else row.model),
        "day": (day.isoformat() if day else None, day.isoformat() if day else None),
    }[by]


def _merged_summary(project_id, http, actor, by, from_date, to, timezone):
    start, end = _date(from_date), _date(to)
    zone = ZoneInfo(timezone)
    with http.app.state.engine.connect() as conn:
        rows = conn.execute(
            select(t.request.c.project_id, t.request.c.id, t.request.c.merge).where(
                t.request.c.project_id == project_id if project_id is not None else true(),
                exists(
                    select(t.project_member.c.project_id).where(
                        t.project_member.c.project_id == t.request.c.project_id,
                        t.project_member.c.actor_id == actor.id,
                    )
                ),
                t.request.c.status == "merged",
                t.request.c.merge["state"].astext == "merged",
            )
        )
        ids = []
        for row in rows:
            if start is None and end is None:
                ids.append((row.project_id, row.id))
                continue
            try:
                stamp = datetime.fromisoformat(row.merge["checkedAt"].replace("Z", "+00:00"))
                if stamp.tzinfo is None:
                    continue
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
            day = stamp.astimezone(zone).date()
            if (start is None or day >= start) and (end is None or day <= end):
                ids.append((row.project_id, row.id))
    if not ids:
        return MergedSummary(requests=0, tokens=None, perRequest=None, missingCalls=0)
    calls, _ = load_calls(project_id, http, actor, by, request_keys=tuple(ids), include_settled=True)
    amounts = [_spent(row, record) for row, record in calls]
    tokens = _sum(amounts)
    return MergedSummary(
        requests=len(ids),
        tokens=tokens,
        perRequest=tokens // len(ids) if tokens is not None else None,
        missingCalls=sum(amount is None for amount in amounts),
    )


def usage_summary(project_id, http, actor, by, from_date=None, to=None):
    with http.app.state.engine.connect() as conn:
        timezone = active_policy(conn, http.app.state.budget_policy, project_id).timezone
    calls, tariffs = load_calls(project_id, http, actor, by, from_date, to, timezone=timezone)
    from aegisflow.api.ask_usage import load_ask_calls

    calls.extend(load_ask_calls(project_id, http, from_date, to, timezone=timezone))
    groups = {}
    for row, record in calls:
        key, label = group_key(row, record, by, timezone)
        groups.setdefault((key, label), []).append((row, record))
    return Summary(
        merged=_merged_summary(project_id, http, actor, by, from_date, to, timezone),
        items=tuple(
            _row(key, label, values, tariffs)
            for (key, label), values in sorted(groups.items(), key=lambda g: (g[0][0] is None, g[0][0] or ""))
        ),
        total=_row(None, None, calls, tariffs),
        timezone=timezone,
    )


@router.get(_PREFIX + "/usage/summary")
def project_usage_summary(
    project_id: str,
    http: Request,
    actor: Annotated[Actor, Depends(require_actor)],
    by: str,
    from_date: Annotated[str | None, Query(alias="from")] = None,
    to: str | None = None,
) -> Summary:
    return usage_summary(project_id, http, actor, by, from_date, to)


@router.get("/api/v1/usage/summary")
def global_usage_summary(
    http: Request,
    actor: Annotated[Actor, Depends(require_actor)],
    by: str,
    from_date: Annotated[str | None, Query(alias="from")] = None,
    to: str | None = None,
) -> Summary:
    return usage_summary(None, http, actor, by, from_date, to)


@router.get(_PREFIX + "/budget")
def budget(
    project_id: str,
    http: Request,
    actor: Annotated[Actor, Depends(require_actor)],
    requestId: str | None = None,
) -> Budget:
    if requestId is not None and "\x00" in requestId:
        raise missing()
    with http.app.state.engine.connect() as conn:
        require_project(actor, project_id, conn)
        policy = active_policy(conn, http.app.state.budget_policy, project_id)
        today = datetime.now(ZoneInfo(policy.timezone)).date().isoformat()
        time = None
        if requestId is not None:
            request = conn.execute(
                select(t.request).where(t.request.c.project_id == project_id, t.request.c.id == requestId)
            ).first()
            if request is None:
                raise missing()
            registry = agent_pins.registries(conn, (request,), http.app.state.registry).get(
                request.agent_version, http.app.state.registry
            )
            workflow_budget = registry.workflows[request.workflow].budget
            limit = (
                request.budget_minutes
                if request.budget_minutes is not None
                else (workflow_budget.max_minutes if workflow_budget else None)
            )
            time = BudgetTime(
                limitMinutes=limit,
                usedMinutes=int(active_seconds(conn, project_id, requestId, datetime.now(UTC)) // 60),
            )
        conditions = [
            and_(
                t.budget_fund.c.project_id == project_id,
                t.budget_fund.c.scope == "project_day",
                t.budget_fund.c.period == today,
            )
        ]
        if requestId is not None:
            conditions.append(
                and_(
                    t.budget_fund.c.project_id == project_id,
                    t.budget_fund.c.scope == "request",
                    t.budget_fund.c.scope_key == requestId,
                )
            )
        if actor.kind == "owner":
            conditions.append(and_(t.budget_fund.c.scope == "global_day", t.budget_fund.c.period == today))
        pending = (
            select(t.reservation_fund.c.fund_id, func.sum(t.reservation_fund.c.held_tokens).label("amount"))
            .join(
                t.reservation,
                and_(
                    t.reservation.c.project_id == t.reservation_fund.c.project_id,
                    t.reservation.c.id == t.reservation_fund.c.reservation_id,
                ),
            )
            .where(t.reservation.c.status == "pending")
            .group_by(t.reservation_fund.c.fund_id)
            .subquery()
        )
        rows = conn.execute(
            select(t.budget_fund, pending.c.amount)
            .outerjoin(pending, pending.c.fund_id == t.budget_fund.c.id)
            .where(or_(*conditions))
        ).all()
    missing_days = tuple(
        FundView(
            scope=scope, key=scope, period=today, limit=limit, spent=0, held=0, pending=0, available=limit
        )
        for scope, limit in (
            ("global_day", policy.global_day_tokens),
            ("project_day", policy.project_day_tokens),
        )
        if (scope != "global_day" or actor.kind == "owner") and not any(row.scope == scope for row in rows)
    )
    return Budget(
        time=time,
        funds=tuple(
            FundView(
                scope=x.scope,
                key=x.scope_key,
                period=x.period,
                limit=x.limit_tokens,
                spent=x.spent_tokens,
                held=x.held_tokens,
                pending=x.amount or 0,
                available=None if x.limit_tokens is None else x.limit_tokens - x.spent_tokens - x.held_tokens,
            )
            for x in rows
        )
        + missing_days,
    )
