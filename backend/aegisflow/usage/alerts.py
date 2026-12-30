"""Cảnh báo theo ngưỡng hiện hành; bên gọi đã khóa quỹ."""

from sqlalchemy import select, update

from aegisflow.db import tables as t
from aegisflow.events import append_event
from aegisflow.usage.funds import time_of
from aegisflow.usage.policy import BudgetPolicy
from aegisflow.usage.policy_rows import active_policy


def _alerts(conn, funds, percent, now, defaults=None):
    if percent is None:
        project = next((f.project_id for f in funds if f.project_id is not None), None)
        percent = active_policy(
            conn, defaults if defaults is not None else BudgetPolicy(), project
        ).alert_percent
    events = []
    ids = [f.id for f in funds if f.scope in ("project_day", "request")]
    rows = conn.execute(select(t.budget_fund).where(t.budget_fund.c.id.in_(ids))).all()
    for row in rows:
        above = (
            row.limit_tokens is not None
            and (row.spent_tokens + row.held_tokens) * 100 >= row.limit_tokens * percent
        )
        if above and row.alerted_at is None:
            conn.execute(
                update(t.budget_fund)
                .where(t.budget_fund.c.id == row.id)
                .values(alerted_at=time_of(conn, now))
            )
            events.append(
                (
                    row.project_id,
                    {
                        "scope": row.scope,
                        "percent": percent,
                        "requestId": row.scope_key if row.scope == "request" else None,
                    },
                )
            )
        elif not above and row.alerted_at is not None:
            conn.execute(update(t.budget_fund).where(t.budget_fund.c.id == row.id).values(alerted_at=None))
    for project, payload in events:
        append_event(conn, project, "budget.alert", payload, actor_id=None)
