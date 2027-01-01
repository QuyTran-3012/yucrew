"""Tổng quan chỉ đọc; mọi số liệu cùng một ảnh chụp PostgreSQL."""

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Request
from sqlalchemy import case, func, literal, select, text, union_all

from aegisflow.api.errors import ApiError
from aegisflow.api.request_views import quota_wait_rows
from aegisflow.api.security import require_actor
from aegisflow.api.sessions import Actor
from aegisflow.api.usage_views import _row, load_calls
from aegisflow.context.agent_versions import AgentVersionState, version_state
from aegisflow.contracts.base import Contract
from aegisflow.contracts.entities import RequestStatus
from aegisflow.db import tables as t
from aegisflow.orchestration.dependencies import waiting_dependencies
from aegisflow.usage.policy import day_of
from aegisflow.usage.policy_rows import active_policies

router = APIRouter()
CLOSED_STATUSES = ("merged", "cancelled")


class ProjectSource(Contract):
    id: str
    name: str


class Runs(Contract):
    queued: int
    running: int


class ProjectOverview(ProjectSource):
    openRequests: dict[str, int]
    runs: Runs
    waitingQuota: int
    nextQuotaTryAt: datetime | None
    waitingDependencies: int
    tokensToday: int | None
    dailyLimit: int | None


class OwnerItem(Contract):
    project: ProjectSource
    requestId: str
    key: str
    title: str
    since: datetime | None
    kind: str
    reason: str | None
    gateRunId: str | None


class OwnerQueue(Contract):
    items: tuple[OwnerItem, ...]
    total: int


class DigestSource(Contract):
    project: ProjectSource
    key: str


class DigestEntry(Contract):
    code: str
    count: int | None
    sources: tuple[DigestSource, ...]


class Digest(Contract):
    since: datetime
    until: datetime
    entries: tuple[DigestEntry, ...]


class Portfolio(Contract):
    agentVersionState: AgentVersionState | None
    projects: tuple[ProjectOverview, ...]
    waitingForOwner: OwnerQueue
    digest: Digest


def _owner_queue(conn, ids, projects):
    r, g, a, s = t.request, t.gate, t.approval, t.stage_run
    gates = (
        select(
            r.c.project_id,
            r.c.id,
            r.c.key,
            r.c.title,
            g.c.opened_at.label("since"),
            g.c.kind,
            literal(None).label("reason"),
            g.c.gate_run_id,
        )
        .select_from(
            r.join(g, (g.c.project_id == r.c.project_id) & (g.c.request_id == r.c.id)).join(
                s, (s.c.project_id == g.c.project_id) & (s.c.id == g.c.gate_run_id)
            )
        )
        .where(
            r.c.project_id.in_(ids),
            ~r.c.status.in_(CLOSED_STATUSES),
            g.c.closed_at.is_(None),
            s.c.status == "waiting_approval",
            ~select(a.c.id)
            .where(a.c.project_id == g.c.project_id, a.c.gate_run_id == g.c.gate_run_id)
            .exists(),
        )
    )
    blocked = select(
        r.c.project_id,
        r.c.id,
        r.c.key,
        r.c.title,
        r.c.updated_at.label("since"),
        case((r.c.blocked_reason == "dependency_cancelled", "dependency_cancelled"), else_=r.c.status).label(
            "kind"
        ),
        r.c.blocked_reason.label("reason"),
        literal(None).label("gate_run_id"),
    ).where(
        r.c.project_id.in_(ids),
        r.c.status.in_(("blocked", "failed")),
        r.c.blocked_reason.is_distinct_from("manager_fixing"),
    )
    pending = union_all(gates, blocked).subquery()
    rows = conn.execute(
        select(pending, func.count().over().label("total"))
        .order_by(pending.c.since.asc().nullsfirst(), pending.c.project_id, pending.c.id, pending.c.kind)
        .limit(50)
    ).all()
    return OwnerQueue(
        total=rows[0].total if rows else 0,
        items=tuple(
            OwnerItem(
                project=projects[row.project_id],
                requestId=row.id,
                key=row.key,
                title=row.title,
                since=row.since,
                kind=row.kind,
                reason=row.reason,
                gateRunId=row.gate_run_id,
            )
            for row in rows
        ),
    )


def _digest(conn, ids, projects, calls, since, until):
    r, e, a, m = t.request, t.event, t.approval, t.manager_decision

    def occurrence(code, project, request, stamp, *conditions):
        return select(
            literal(code).label("code"), project.label("project_id"), request.label("request_id")
        ).where(project.in_(ids), stamp >= since, stamp < until, *conditions)

    events = union_all(
        occurrence("requests_created", r.c.project_id, r.c.id, r.c.created_at),
        occurrence(
            "requests_merged",
            e.c.project_id,
            e.c.payload["requestId"].astext,
            e.c.created_at,
            e.c.type == "request.merged",
        ),
        occurrence(
            "cli_switches",
            e.c.project_id,
            e.c.payload["requestId"].astext,
            e.c.created_at,
            e.c.type == "stage.cli_switched",
        ),
        occurrence(
            "account_switches",
            e.c.project_id,
            e.c.payload["requestId"].astext,
            e.c.created_at,
            e.c.type == "stage.account_switched",
        ),
        occurrence("gates_decided", a.c.project_id, a.c.request_id, a.c.decided_at),
        occurrence(
            "automatic_retries",
            m.c.project_id,
            m.c.request_id,
            m.c.at,
            m.c.action == "granted",
            m.c.cause != "owner",
        ),
    ).subquery()
    grouped = (
        select(events.c.code, events.c.project_id, r.c.key, func.count().label("amount"))
        .join(r, (r.c.project_id == events.c.project_id) & (r.c.id == events.c.request_id))
        .group_by(events.c.code, events.c.project_id, r.c.key)
        .subquery()
    )
    ranked = select(
        grouped,
        func.sum(grouped.c.amount).over(partition_by=grouped.c.code).label("total"),
        func.row_number()
        .over(partition_by=grouped.c.code, order_by=(grouped.c.project_id, grouped.c.key))
        .label("rank"),
    ).subquery()
    rows = conn.execute(
        select(ranked).where(ranked.c.rank <= 10).order_by(ranked.c.code, ranked.c.rank)
    ).all()
    entries = {}
    for code in (
        "requests_created",
        "requests_merged",
        "gates_decided",
        "automatic_retries",
        "cli_switches",
        "account_switches",
    ):
        selected = [row for row in rows if row.code == code]
        entries[code] = DigestEntry(
            code=code,
            count=int(selected[0].total) if selected else 0,
            sources=tuple(DigestSource(project=projects[row.project_id], key=row.key) for row in selected),
        )
    merged = entries["requests_merged"]
    fallback = []
    for row in conn.execute(
        select(r.c.project_id, r.c.key, r.c.merge["checkedAt"].astext.label("stamp")).where(
            r.c.project_id.in_(ids),
            r.c.merge["state"].astext == "merged",
            ~select(e.c.stream_seq)
            .where(
                e.c.project_id == r.c.project_id,
                e.c.type == "request.merged",
                e.c.payload["requestId"].astext == r.c.id,
            )
            .exists(),
        )
    ):
        try:
            stamp = datetime.fromisoformat(row.stamp) if row.stamp is not None else None
        except ValueError:
            stamp = None
        if stamp is not None and stamp.utcoffset() is not None and since <= stamp < until:
            fallback.append(DigestSource(project=projects[row.project_id], key=row.key))
    entries["requests_merged"] = merged.model_copy(
        update={
            "count": (merged.count or 0) + len(fallback),
            "sources": tuple(sorted((*merged.sources, *fallback), key=lambda s: (s.project.id, s.key)))[:10],
        }
    )
    period_calls = []
    for row, record in calls:
        stamp = record.observed_at if record is not None else row.ended_at
        if stamp is not None and since <= stamp < until:
            period_calls.append((row, record))
    sources = sorted({(row.project_id, row.request_key) for row, _ in period_calls})[:10]
    entries["tokens_settled"] = DigestEntry(
        code="tokens_settled",
        count=_row(None, None, period_calls, ()).spent,
        sources=tuple(DigestSource(project=projects[p], key=key) for p, key in sources),
    )
    return Digest(since=since, until=until, entries=tuple(entries.values()))


def project_daily_usage(conn, http, actor, ids, until, since):
    defaults = http.app.state.budget_policy
    policies = active_policies(conn, defaults, ids)
    current = next(iter(policies.values()), defaults)
    today = day_of(current, until)
    funds = {
        row.project_id: row.limit_tokens
        for row in conn.execute(
            select(t.budget_fund).where(
                t.budget_fund.c.project_id.in_(ids),
                t.budget_fund.c.scope == "project_day",
                t.budget_fund.c.period == today,
            )
        )
    }
    # Hai ngày luôn phủ hết "hôm nay" theo múi giờ của ngân sách.
    calls, _ = load_calls(
        None,
        http,
        actor,
        "project",
        connection=conn,
        project_ids=ids,
        observed_since=min(since, until - timedelta(days=2)),
    )
    daily = defaultdict(list)
    for row, record in calls:
        stamp = record.observed_at if record is not None else row.ended_at
        if stamp is not None and stamp.astimezone(ZoneInfo(current.timezone)).date().isoformat() == today:
            daily[row.project_id].append((row, record))
    return {
        pid: (
            _row(None, None, daily[pid], ()).spent,
            funds[pid] if pid in funds else policies[pid].project_day_tokens,
        )
        for pid in ids
    }, calls


def _snapshot(conn, http, actor, since):
    until = conn.scalar(select(func.now()))
    since = since if since is not None else until - timedelta(days=1)
    if since.utcoffset() is None or since > until or since < until - timedelta(days=31):
        raise ApiError(422, "invalid_period", "The period is not valid")
    p, member, r, s = t.project, t.project_member, t.request, t.stage_run
    projects = {
        row.id: ProjectSource(id=row.id, name=row.name)
        for row in conn.execute(
            select(p.c.id, p.c.name)
            .join(member, member.c.project_id == p.c.id)
            .where(member.c.actor_id == actor.id)
            .order_by(p.c.name, p.c.id)
        )
    }
    ids = tuple(projects)
    counts = defaultdict(
        lambda: {status.value: 0 for status in RequestStatus if status not in CLOSED_STATUSES}
    )
    for row in conn.execute(
        select(r.c.project_id, r.c.status, func.count().label("amount"))
        .where(r.c.project_id.in_(ids), ~r.c.status.in_(CLOSED_STATUSES), ~r.c.draft)
        .group_by(r.c.project_id, r.c.status)
    ):
        counts[row.project_id][row.status] = row.amount
    runs = defaultdict(dict)
    for row in conn.execute(
        select(s.c.project_id, s.c.status, func.count().label("amount"))
        .where(s.c.project_id.in_(ids), s.c.status.in_(("queued", "running")))
        .group_by(s.c.project_id, s.c.status)
    ):
        runs[row.project_id][row.status] = row.amount
    dependencies = waiting_dependencies().subquery()
    waiting = dict(
        conn.execute(
            select(dependencies.c.project_id, func.count(func.distinct(dependencies.c.dependent_id)))
            .join(r, (r.c.project_id == dependencies.c.project_id) & (r.c.id == dependencies.c.dependent_id))
            .where(r.c.project_id.in_(ids), ~r.c.status.in_(CLOSED_STATUSES), ~r.c.draft)
            .group_by(dependencies.c.project_id)
        ).all()
    )
    quota = quota_wait_rows(http.app.state.registry).subquery()
    quota_counts = {
        row.project_id: row
        for row in conn.execute(
            select(
                quota.c.project_id,
                func.count(func.distinct(quota.c.request_id)).label("amount"),
                func.min(quota.c.not_before).label("next_try"),
            )
            .where(quota.c.project_id.in_(ids))
            .group_by(quota.c.project_id)
        )
    }
    usage, calls = project_daily_usage(conn, http, actor, ids, until, since)
    return Portfolio(
        agentVersionState=version_state(conn, http.app.state.agent_bundle),
        projects=tuple(
            ProjectOverview(
                **project.model_dump(),
                openRequests=counts[pid],
                runs=Runs(queued=runs[pid].get("queued", 0), running=runs[pid].get("running", 0)),
                waitingQuota=quota_counts[pid].amount if pid in quota_counts else 0,
                nextQuotaTryAt=quota_counts[pid].next_try if pid in quota_counts else None,
                waitingDependencies=waiting.get(pid, 0),
                tokensToday=usage[pid][0],
                dailyLimit=usage[pid][1],
            )
            for pid, project in projects.items()
        ),
        waitingForOwner=_owner_queue(conn, ids, projects),
        digest=_digest(conn, ids, projects, calls, since, until),
    )


@router.get("/api/v1/portfolio")
def portfolio(
    http: Request, actor: Annotated[Actor, Depends(require_actor)], since: datetime | None = None
) -> Portfolio:
    with http.app.state.engine.connect() as base:
        conn = base.execution_options(isolation_level="REPEATABLE READ")
        with conn.begin():
            conn.execute(text("SET TRANSACTION READ ONLY"))
            return _snapshot(conn, http, actor, since)
