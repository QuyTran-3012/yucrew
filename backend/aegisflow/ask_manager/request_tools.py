"""Các phép đọc request trong phạm vi được cấp."""

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from typing import cast as type_cast

from pydantic import Field
from sqlalchemy import Connection, and_, case, cast, func, select, true, tuple_
from sqlalchemy.dialects.postgresql import JSONB

from aegisflow.api.decisions import expand_tasks
from aegisflow.api.request_views import _skip_reason
from aegisflow.ask_manager.access import Scope
from aegisflow.ask_manager.sources import Source
from aegisflow.ask_manager.tool_types import MAX_ROWS, ToolResult
from aegisflow.context import agent_pins
from aegisflow.context.projection import mask_secrets
from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t
from aegisflow.orchestration.registry import Registry

Short = Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[^\x00]+$")]
Days = Annotated[int, Field(strict=True, ge=1, le=30)]


class ListRequestsArgs(Contract):
    status: Short | None = None
    waiting_for_owner: bool | None = None


class GetRequestArgs(Contract):
    key: Short
    project_id: Short | None = None


class ListDecisionsArgs(Contract):
    days: Days = 7
    key: Short | None = None


def _masked(value: str) -> str:
    return mask_secrets(value.encode()).decode("utf-8", "replace")


def _query(scope: Scope):
    r, p, g, a, s, op = t.request, t.project, t.gate, t.approval, t.stage_run, t.external_operation
    pending = (
        select(g.c.gate_run_id)
        .where(
            g.c.project_id == r.c.project_id,
            g.c.request_id == r.c.id,
            g.c.closed_at.is_(None),
            ~select(a.c.id)
            .where(a.c.project_id == g.c.project_id, a.c.gate_run_id == g.c.gate_run_id)
            .exists(),
        )
        .exists()
    )
    quota = (
        select(s.c.id)
        .where(
            s.c.project_id == r.c.project_id,
            s.c.request_id == r.c.id,
            s.c.status == "queued",
            s.c.reason == "quota",
            s.c.not_before.is_not(None),
        )
        .exists()
    )
    owner = pending | and_(
        r.c.status == "blocked",
        r.c.blocked_reason.is_distinct_from("dependency_cancelled"),
        r.c.blocked_reason.is_distinct_from("manager_fixing"),
    )
    dependency = t.request_dependency
    needed = r.alias("needed")
    waiting_dependency = (
        select(dependency.c.request_id)
        .select_from(
            dependency.join(
                needed,
                and_(
                    needed.c.project_id == dependency.c.project_id,
                    needed.c.id == dependency.c.needs_request_id,
                ),
            )
        )
        .where(
            dependency.c.project_id == r.c.project_id,
            dependency.c.request_id == r.c.id,
            needed.c.status != "merged",
            r.c.base_sha.is_(None),
        )
        .exists()
    )
    waiting = case(
        (r.c.blocked_reason == "manager_fixing", "manager"),
        (owner, "owner"),
        (quota, "quota"),
        ((r.c.blocked_reason == "dependency_cancelled") | waiting_dependency, "dependency"),
        else_=None,
    )
    pr = (
        select(op.c.receipt["number"].as_integer())
        .where(
            op.c.project_id == r.c.project_id,
            op.c.request_id == r.c.id,
            op.c.kind == "pull_request",
            op.c.status == "confirmed",
        )
        .order_by(op.c.created_at.desc(), op.c.id.desc())
        .limit(1)
        .scalar_subquery()
    )
    return select(
        r.c.id,
        r.c.project_id,
        r.c.key,
        p.c.name,
        r.c.title,
        r.c.status,
        r.c.current_stage_id,
        r.c.updated_at,
        r.c.blocked_reason,
        r.c.workflow,
        r.c.touches_ui,
        r.c.touches_backend,
        r.c.has_approved_baseline,
        r.c.design_choice,
        r.c.design_scope,
        r.c.intake_facts,
        r.c.agent_version,
        waiting.label("waiting_for"),
        pr.label("pr_number"),
    ).select_from(r.join(p, p.c.id == r.c.project_id)).where(r.c.project_id.in_(scope.project_ids)), owner


_COLUMNS = (
    "key",
    "project_id",
    "project",
    "title",
    "status",
    "current_stage",
    "waiting_for",
    "pr_number",
    "blocked_reason",
    "updated",
)


def _values(x):
    return (
        x.key,
        x.project_id,
        _masked(x.name),
        _masked(x.title),
        x.status,
        x.current_stage_id,
        x.waiting_for,
        x.pr_number,
        x.blocked_reason,
        x.updated_at.isoformat(),
    )


def list_requests(
    conn: Connection, scope: Scope, args: ListRequestsArgs, now: datetime | None = None
) -> ToolResult:
    now = now or datetime.now(UTC)
    r = t.request
    query, owner = _query(scope)
    if args.status is not None:
        query = query.where(r.c.status == args.status)
    if args.waiting_for_owner is not None:
        query = query.where(func.coalesce(owner, False) == args.waiting_for_owner)
    records = conn.execute(
        query.order_by(r.c.updated_at.desc(), r.c.project_id, r.c.id).limit(MAX_ROWS + 1)
    ).all()
    return ToolResult(
        name="list_requests",
        columns=_COLUMNS,
        rows=tuple(_values(x) for x in records[:MAX_ROWS]),
        sources=tuple(
            Source(kind="request", project_id=x.project_id, source_id=x.id) for x in records[:MAX_ROWS]
        ),
        more=len(records) > MAX_ROWS,
        as_of=now,
    )


def list_decisions(
    conn: Connection, scope: Scope, args: ListDecisionsArgs, now: datetime | None = None
) -> ToolResult:
    now = now or datetime.now(UTC)
    d, r = t.manager_decision, t.request
    query = (
        select(d.c.id, d.c.project_id, d.c.at, r.c.key, d.c.code, d.c.action, d.c.remaining_retries)
        .select_from(d.join(r, and_(d.c.project_id == r.c.project_id, d.c.request_id == r.c.id)))
        .where(
            d.c.project_id.in_(scope.project_ids), d.c.at >= now - timedelta(days=args.days), d.c.at <= now
        )
    )
    if args.key is not None:
        query = query.where(r.c.key == args.key)
    records = conn.execute(query.order_by(d.c.at.desc(), d.c.project_id, d.c.id).limit(MAX_ROWS + 1)).all()
    return ToolResult(
        name="list_decisions",
        columns=("time", "key", "code", "action", "remaining_retries"),
        rows=tuple(
            (x.at.isoformat(), x.key, x.code, x.action, x.remaining_retries) for x in records[:MAX_ROWS]
        ),
        sources=tuple(
            Source(kind="decision", project_id=x.project_id, source_id=x.id) for x in records[:MAX_ROWS]
        ),
        more=len(records) > MAX_ROWS,
        as_of=now,
    )


def get_request(
    conn: Connection, scope: Scope, args: GetRequestArgs, registry: Registry, now: datetime | None = None
) -> ToolResult:
    now = now or datetime.now(UTC)
    r, s, task, plan = t.request, t.stage_run, t.task, t.plan
    query, _ = _query(scope)
    query = query.where(r.c.key == args.key)
    if args.project_id is not None:
        query = query.where(r.c.project_id == args.project_id)
    requests = conn.execute(
        query.order_by(r.c.updated_at.desc(), r.c.project_id, r.c.id).limit(MAX_ROWS + 1)
    ).all()
    ids = tuple((x.project_id, x.id) for x in requests)
    runs = conn.execute(
        select(
            s.c.project_id,
            s.c.request_id,
            s.c.id,
            s.c.stage_id,
            s.c.scope,
            s.c.status,
            s.c.run_no,
            task.c.key.label("task_key"),
        )
        .select_from(s.outerjoin(task, and_(task.c.project_id == s.c.project_id, task.c.id == s.c.task_id)))
        .where(s.c.project_id.in_(scope.project_ids), tuple_(s.c.project_id, s.c.request_id).in_(ids))
        .order_by(s.c.seq)
    ).all()
    latest = (
        select(func.max(plan.c.version))
        .where(plan.c.project_id == r.c.project_id, plan.c.request_id == r.c.id)
        .correlate(r)
        .scalar_subquery()
    )
    entries = func.jsonb_array_elements(plan.c.payload["tasks"]).table_valued("value").alias("entries")
    plans = conn.execute(
        select(
            plan.c.project_id,
            plan.c.request_id,
            cast(entries.c.value, JSONB)["key"].astext.label("key"),
            cast(entries.c.value, JSONB)["depends_on"].label("depends_on"),
        )
        .select_from(
            plan.join(r, and_(r.c.project_id == plan.c.project_id, r.c.id == plan.c.request_id)).join(
                entries, true()
            )
        )
        .where(
            plan.c.project_id.in_(scope.project_ids),
            tuple_(plan.c.project_id, plan.c.request_id).in_(ids),
            plan.c.version == latest,
        )
    ).all()
    registries = agent_pins.registries(conn, requests, registry)
    rows = []
    sources = set()
    for request in requests:
        graph = {
            x.key: x.depends_on or ()
            for x in plans
            if (x.project_id, x.request_id) == (request.project_id, request.id)
        }
        for step in expand_tasks(
            registries.get(request.agent_version, registry), type_cast(Any, request), graph
        )[0]:
            matching = [
                x
                for x in runs
                if (x.project_id, x.request_id, x.stage_id, x.scope, x.task_key)
                == (request.project_id, request.id, step.stage_id, step.scope, step.task_key)
            ]
            last = matching[-1] if matching else None
            rows.append(
                (
                    _values(request)
                    + (
                        step.stage_id,
                        step.scope,
                        step.task_key,
                        "skipped" if step.skipped else last.status if last else "queued",
                        _skip_reason(step.reason),
                        last.run_no if last else None,
                        last.status if last else None,
                    ),
                    request,
                    last,
                )
            )
    for _, request, last in rows[:MAX_ROWS]:
        sources.add(Source(kind="request", project_id=request.project_id, source_id=request.id))
        if last:
            sources.add(Source(kind="stage_run", project_id=request.project_id, source_id=last.id))
    return ToolResult(
        name="get_request",
        columns=_COLUMNS
        + ("stage", "scope", "task_key", "state", "skip_reason", "last_run_number", "last_outcome"),
        rows=tuple(item[0] for item in rows[:MAX_ROWS]),
        sources=tuple(sorted(sources)),
        more=len(rows) > MAX_ROWS or len(requests) > MAX_ROWS,
        as_of=now,
    )
