"""Số liệu chỉ đọc cho Ask Manager."""

import json
import re
from datetime import UTC, datetime, time, timedelta
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import Field
from sqlalchemy import Connection, select

from aegisflow.api.ask_usage import ask_calls
from aegisflow.api.errors import ApiError
from aegisflow.api.fleet import load_fleet
from aegisflow.api.usage_views import _row, group_key, load_calls
from aegisflow.ask_manager.access import Scope, require_owner
from aegisflow.ask_manager.sources import Source
from aegisflow.ask_manager.tool_types import MAX_ROWS, ToolResult
from aegisflow.context.projection import mask_secrets
from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t
from aegisflow.orchestration.registry import Registry


class FleetStatsArgs(Contract):
    project_id: str | None = None


def fleet_stats(
    conn: Connection, scope: Scope, args: FleetStatsArgs, registry: Registry, now: datetime | None = None
) -> ToolResult:
    now = now or datetime.now(UTC)
    if args.project_id is not None and args.project_id not in scope.project_ids:
        raise ApiError(404, "not_found", "Not found")
    projects = (args.project_id,) if args.project_id is not None else scope.project_ids
    if not projects:
        raise ApiError(404, "not_found", "Not found")
    fleet = load_fleet(conn, registry, projects, now)
    sources = tuple(Source(kind="project_figures", project_id=p, source_id=p) for p in projects)
    return ToolResult(
        name="fleet_stats",
        columns=(
            "role",
            "current_sample",
            "current_passed",
            "current_rate",
            "previous_sample",
            "previous_passed",
            "previous_rate",
            "tokens24h",
            "cost24h",
            "missingUsage24h",
            "change",
        ),
        rows=tuple(
            (
                row.role,
                row.current.valid,
                row.current.passed,
                row.current.rate if row.current.rate is not None else "too_few",
                row.previous.valid,
                row.previous.passed,
                row.previous.rate if row.previous.rate is not None else "too_few",
                row.tokens24h,
                json.dumps(row.cost24h, sort_keys=True) if row.cost24h is not None else None,
                row.missingUsage24h,
                row.change,
            )
            for row in fleet[:MAX_ROWS]
        ),
        text="Only simulated runs so far."
        if any("simulated" in row.sources for row in fleet)
        and not any("real" in row.sources for row in fleet)
        else None,
        more=len(fleet) > MAX_ROWS,
        sources=sources,
        as_of=now,
    )


def accounts_status(conn: Connection, scope: Scope, now: datetime | None = None) -> ToolResult:
    """Chỉ trả trạng thái tài khoản cho owner."""
    require_owner(scope)
    now = now or datetime.now(UTC)
    account = t.runtime_account
    records = conn.execute(
        select(
            account.c.label,
            account.c.provider,
            account.c.kind,
            account.c.status,
            account.c.enabled,
            account.c.needs_signin_at,
            account.c.quota_exhausted_at,
            account.c.quota_reset_at,
            account.c.next_try_at,
            account.c.rate_limited_until,
        )
        .order_by(account.c.provider, account.c.position, account.c.id)
        .limit(MAX_ROWS + 1)
    ).all()
    rows = []
    for item in records[:MAX_ROWS]:
        label = mask_secrets(item.label.encode()).decode("utf-8", "replace")
        if re.search(r"[/\\@]", label):
            label = "[withheld]"
        # Cùng thứ tự điều kiện tài khoản của select_route.
        exhausted = bool(
            item.quota_exhausted_at and (item.quota_reset_at is None or item.quota_reset_at > now)
        )
        reason = (
            "revoked"
            if item.status == "revoked"
            else "account_disabled"
            if not item.enabled
            else "needs_signin"
            if item.needs_signin_at
            else "rate_limited"
            if item.rate_limited_until and item.rate_limited_until > now
            else "quota"
            if exhausted and (item.next_try_at is None or item.next_try_at > now)
            else None
        )
        retry = (
            item.quota_reset_at or item.next_try_at
            if reason == "quota"
            else (item.rate_limited_until if reason == "rate_limited" else None)
        )
        rows.append(
            (
                label,
                item.provider,
                item.kind,
                item.status,
                reason,
                "exhausted" if exhausted else ("available" if item.quota_exhausted_at else "unknown"),
                retry.isoformat() if retry else None,
            )
        )
    return ToolResult(
        name="accounts_status",
        columns=("label", "provider", "kind", "status", "reason", "quota_state", "returns_at"),
        rows=tuple(rows),
        more=len(records) > MAX_ROWS,
        sources=(Source(kind="system_figures", project_id=None, source_id="accounts"),),
        as_of=now,
    )


class CostSummaryArgs(Contract):
    days: Annotated[int, Field(strict=True, ge=1, le=30)] = 7
    by: Literal["day", "project", "stage", "model"] = "day"
    project_id: str | None = None


def cost_summary(
    conn: Connection, scope: Scope, args: CostSummaryArgs, timezone: str, now: datetime | None = None
) -> ToolResult:
    """Gộp hai sổ trong đúng tập project được phép (E6): "All" của owner cũng là tập đó."""
    now = now or datetime.now(UTC)
    if args.project_id is not None and args.project_id not in scope.project_ids:
        raise ApiError(404, "not_found", "Not found")
    projects = (args.project_id,) if args.project_id is not None else scope.project_ids
    if not projects:
        raise ApiError(404, "not_found", "Not found")
    zone = ZoneInfo(timezone)
    end = now.astimezone(zone).date()
    start = end - timedelta(days=args.days - 1)
    calls, tariffs = load_calls(
        None,
        None,
        None,
        "project",
        connection=conn,
        project_ids=projects,
        projects_already_checked=True,
        observed_since=datetime.combine(start, time.min, zone),
        observed_before=datetime.combine(end + timedelta(days=1), time.min, zone),
    )
    calls.extend(
        ask_calls(
            conn,
            timezone,
            project_ids=projects,
            single_project=args.project_id,
            since=start,
            to=end,
        )
    )
    calls = [
        (row, record)
        for row, record in calls
        if (stamp := ((record.observed_at if record else None) or row.ended_at)) is not None
        and start <= stamp.astimezone(zone).date() <= end
    ]
    groups: dict[tuple[str | None, str | None], list] = {}
    for row, record in calls:
        key = group_key(row, record, args.by, timezone)
        groups.setdefault(key, []).append((row, record))
    items = [
        _row(key, label, values, tariffs)
        for (key, label), values in sorted(
            groups.items(), key=lambda pair: (pair[0][0] is None, pair[0][0] or "")
        )
    ]

    def values(label, row):
        return (
            label,
            row.calls,
            row.missingCalls,
            row.spent,
            row.input,
            row.cacheRead,
            row.cacheWrite,
            row.output,
            row.failedTokens,
            row.repairTokens,
            json.dumps(row.cost, sort_keys=True),
            row.unpricedCalls,
        )

    sources = tuple(Source(kind="project_figures", project_id=p, source_id=p) for p in projects)
    return ToolResult(
        name="cost_summary",
        columns=(
            "group",
            "calls",
            "unknown_calls",
            "tokens",
            "input",
            "cache_read",
            "cache_write",
            "output",
            "failed_tokens",
            "repair_tokens",
            "cost",
            "unpriced_calls",
        ),
        rows=tuple(values(x.label, x) for x in items[: MAX_ROWS - 1])
        + (values("total", _row(None, None, calls, tariffs)),),
        text=f"Period: {start.isoformat()} to {end.isoformat()} ({timezone}). "
        "Only projects this person may see.",
        more=len(items) >= MAX_ROWS,
        sources=sources,
        as_of=now,
    )
