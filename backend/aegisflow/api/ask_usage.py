"""Đọc sổ Ask Manager cho báo cáo Cost."""

from datetime import date
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, func, select

from aegisflow.contracts.usage import UsageRecord
from aegisflow.db import tables as t


def load_ask_calls(project_id, http, from_date, to, *, timezone=None):
    from aegisflow.api.usage_views import _date

    with http.app.state.engine.connect() as conn:
        return ask_calls(
            conn,
            timezone or http.app.state.budget_policy.timezone,
            project_ids=None,
            single_project=project_id,
            since=_date(from_date),
            to=_date(to),
        )


def ask_calls(
    conn: Connection,
    timezone: str,
    *,
    project_ids: tuple[str, ...] | None,
    single_project: str | None,
    since: date | None,
    to: date | None,
):
    links = (
        select(
            t.ask_call_project.c.call_id,
            func.count().label("count"),
            func.min(t.ask_call_project.c.project_id).label("project_id"),
            func.count().filter(~t.ask_call_project.c.project_id.in_(project_ids or ())).label("outside"),
        )
        .group_by(t.ask_call_project.c.call_id)
        .subquery()
    )
    query = (
        select(t.ask_call, links.c.count, links.c.project_id, t.project.c.name.label("project_name"))
        .outerjoin(links, links.c.call_id == t.ask_call.c.id)
        .outerjoin(t.project, t.project.c.id == links.c.project_id)
        .where(t.ask_call.c.send_state != "prepared", t.ask_call.c.status.in_(("settled", "pending")))
    )
    if single_project is not None:
        query = query.where(links.c.count == 1, links.c.project_id == single_project)
    if project_ids is not None:
        query = query.where(links.c.count > 0, links.c.outside == 0)
    rows = conn.execute(query).all()
    zone = ZoneInfo(timezone)
    calls = []
    for item in rows:
        usage = UsageRecord.model_validate(item.usage) if item.usage is not None else None
        if usage is not None and usage.model is None:
            usage = usage.model_copy(update={"model": item.model})
        stamp = (usage.observed_at if usage else None) or item.pending_since or item.settled_at
        day = stamp.astimezone(zone).date() if stamp else None
        if (since and (day is None or day < since)) or (to and (day is None or day > to)):
            continue
        only_project = item.count == 1
        row = SimpleNamespace(
            source="ask_manager",
            settled_spent=item.spent_tokens if item.status == "settled" else None,
            record_id=item.id,
            project_id=item.project_id if only_project else None,
            project_name=item.project_name if only_project else None,
            cli="ask-manager",
            provider=item.provider,
            request_id=None,
            request_key=None,
            request_title=None,
            task_id=None,
            task_key=None,
            task_title=None,
            stage_id=None,
            attempt_id=None,
            generation=None,
            model=item.model,
            error_kind=None,
            run_no=1,
            started_at=item.sent_at,
            ended_at=stamp,
            reservation_status=item.status,
        )
        calls.append((row, usage if item.status == "settled" else None))
    return calls
