"""Tổng hợp Fleet theo cùng mốc và phạm vi project."""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from sqlalchemy import and_, distinct, func, or_, select
from sqlalchemy.engine import Connection

from aegisflow.api.security import require_actor, require_project
from aegisflow.api.sessions import Actor
from aegisflow.api.usage_views import _row, load_calls
from aegisflow.api.views import View
from aegisflow.db import tables as t
from aegisflow.orchestration.registry import Registry

router = APIRouter()
_ROLES = (
    "manager",
    "planner",
    "developer",
    "designer",
    "tester",
    "verification",
    "reviewer",
    "analyst",
    "worker",
)
_REPORTS = {"verify", "design_check", "browser_qa", "security"}


class Window(View):
    valid: int
    passed: int
    rate: float | None


class FleetRow(View):
    role: str
    sources: tuple[str, ...]
    state: Literal["running", "idle"]
    current: Window
    previous: Window
    change: float | None
    tokens24h: int | None
    cost24h: dict[str, str] | None
    missingUsage24h: int
    decisions7d: int | None


class Fleet(View):
    asOf: datetime
    rows: tuple[FleetRow, ...]
    unknownStages: int


def _role(registry: Registry, stage_id: str) -> str | None:
    stage = registry.stages.get(stage_id)
    if stage is None:
        return None
    if stage.kind == "deterministic":
        return "verification" if any(x.name in _REPORTS for x in stage.all_outputs) else "worker"
    return stage.role if stage.role in _ROLES else None


def _load_fleet(conn: Connection, registry: Registry, project_ids: tuple[str, ...], now: datetime) -> Fleet:
    a, s = t.attempt, t.stage_run
    week = now - timedelta(days=7)
    fortnight = now - timedelta(days=14)
    valid = and_(a.c.executor == "real", a.c.outcome.in_(("passed", "failed")))
    rows = conn.execute(
        select(
            s.c.stage_id,
            a.c.executor,
            func.count().label("count"),
            func.count().filter(and_(a.c.ended_at >= week, a.c.ended_at < now, valid)).label("current"),
            func.count()
            .filter(and_(a.c.ended_at >= week, a.c.ended_at < now, valid, a.c.outcome == "passed"))
            .label("current_passed"),
            func.count()
            .filter(and_(a.c.ended_at >= fortnight, a.c.ended_at < week, valid))
            .label("previous"),
            func.count()
            .filter(and_(a.c.ended_at >= fortnight, a.c.ended_at < week, valid, a.c.outcome == "passed"))
            .label("previous_passed"),
            func.count()
            .filter(
                or_(
                    and_(a.c.ended_at >= week, a.c.ended_at < now),
                    and_(a.c.ended_at.is_(None), a.c.started_at >= week, a.c.started_at < now),
                )
            )
            .label("recent"),
            func.count().filter(a.c.ended_at.is_(None)).label("running"),
        )
        .select_from(a.join(s, and_(s.c.project_id == a.c.project_id, s.c.id == a.c.stage_run_id)))
        .where(
            a.c.project_id.in_(project_ids),
            or_(and_(a.c.ended_at >= fortnight, a.c.ended_at < now), a.c.ended_at.is_(None)),
        )
        .group_by(s.c.stage_id, a.c.executor)
    ).all()
    decisions = (
        conn.scalar(
            select(func.count(distinct(t.manager_decision.c.id))).where(
                t.manager_decision.c.project_id.in_(project_ids),
                t.manager_decision.c.at >= week,
                t.manager_decision.c.at < now,
            )
        )
        or 0
    )
    calls, tariffs = load_calls(
        None,
        None,
        None,
        "project",
        connection=conn,
        project_ids=project_ids,
        observed_since=now - timedelta(days=1),
        observed_before=now,
        executor="real",
        projects_already_checked=True,
    )
    grouped: dict[str, list] = {}
    for call in calls:
        role = _role(registry, call[0].stage_id)
        if role is not None:
            grouped.setdefault(role, []).append(call)
    result = []
    for role in _ROLES:
        entries = [r for r in rows if _role(registry, r.stage_id) == role]
        if role != "manager" and not entries:
            continue

        def window(name: str, values=entries) -> Window:
            count = sum(getattr(r, name) for r in values)
            passed = sum(getattr(r, name + "_passed") for r in values)
            return Window(valid=count, passed=passed, rate=passed / count if count >= 5 else None)

        current, previous = window("current"), window("previous")
        role_calls = grouped.get(role, []) if role != "manager" else []
        usage = _row(None, None, role_calls, tariffs)
        missing = len(
            {
                row.attempt_id
                for row, record in role_calls
                if record is None or record.total_status != "complete"
            }
        )
        result.append(
            FleetRow(
                role=role,
                sources=tuple(sorted({r.executor for r in entries if r.recent})),
                state="running" if any(r.running for r in entries) else "idle",
                current=current,
                previous=previous,
                change=current.rate - previous.rate
                if current.rate is not None and previous.rate is not None
                else None,
                tokens24h=None if missing else usage.spent,
                cost24h=None if missing or usage.unpricedCalls else usage.cost,
                missingUsage24h=missing,
                decisions7d=decisions if role == "manager" else None,
            )
        )
    return Fleet(
        asOf=now,
        rows=tuple(result),
        unknownStages=sum(r._mapping["count"] for r in rows if r.stage_id not in registry.stages),
    )


def load_fleet(
    conn: Connection, registry: Registry, project_ids: tuple[str, ...], now: datetime
) -> tuple[FleetRow, ...]:
    return _load_fleet(conn, registry, project_ids, now).rows


@router.get("/api/v1/fleet")
def fleet(
    http: Request, actor: Annotated[Actor, Depends(require_actor)], projectId: str | None = None
) -> Fleet:
    now = datetime.now(UTC)
    with http.app.state.engine.connect() as conn:
        if projectId is not None:
            require_project(actor, projectId, conn)
            projects = (projectId,)
        else:
            projects = tuple(
                conn.scalars(
                    select(t.project_member.c.project_id).where(t.project_member.c.actor_id == actor.id)
                )
            )
        return _load_fleet(conn, http.app.state.registry, projects, now)
