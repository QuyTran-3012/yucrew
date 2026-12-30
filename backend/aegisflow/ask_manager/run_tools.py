"""Đọc các lượt chạy trong phạm vi project."""

import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated

from pydantic import Field
from sqlalchemy import BigInteger, Connection, and_, case, cast, func, select
from sqlalchemy.dialects.postgresql import aggregate_order_by

from aegisflow.api.blobs import BlobStore
from aegisflow.ask_manager.access import Scope
from aegisflow.ask_manager.request_tools import Days, Short, _masked
from aegisflow.ask_manager.sources import Source
from aegisflow.ask_manager.tool_types import MAX_ROWS, ToolResult
from aegisflow.context.projection import mask_secrets
from aegisflow.contracts.artifacts import ArtifactError
from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t
from aegisflow.orchestration.registry import Registry

MAX_LOG = 6000
HEAD = 1500
CUT = "\n[truncated]\n"


class ListFailuresArgs(Contract):
    days: Days = 7
    role: Short | None = None
    project_id: Short | None = None


class GetRunArgs(Contract):
    key: Short
    run_no: Annotated[int, Field(strict=True, ge=1)]
    stage: Short | None = None
    project_id: Short | None = None
    log: bool = False


def list_failures(
    conn: Connection, scope: Scope, args: ListFailuresArgs, registry: Registry, now: datetime | None = None
) -> ToolResult:
    now = now or datetime.now(UTC)
    s, a, r, p = t.stage_run, t.attempt, t.request, t.project
    stats = (
        select(
            a.c.project_id,
            a.c.stage_run_id,
            func.count().label("attempts"),
            func.max(a.c.ended_at).label("ended"),
            func.array_agg(aggregate_order_by(a.c.error_kind, a.c.generation.desc()))[1].label("error_kind"),
        )
        .where(a.c.project_id.in_(scope.project_ids))
        .group_by(a.c.project_id, a.c.stage_run_id)
        .subquery()
    )
    query = (
        select(
            s.c.id,
            s.c.project_id,
            r.c.key,
            p.c.name,
            s.c.stage_id,
            s.c.run_no,
            func.coalesce(s.c.reason, stats.c.error_kind).label("reason"),
            stats.c.attempts,
            stats.c.ended,
        )
        .select_from(
            s.join(r, and_(r.c.project_id == s.c.project_id, r.c.id == s.c.request_id))
            .join(p, p.c.id == s.c.project_id)
            .join(stats, and_(stats.c.project_id == s.c.project_id, stats.c.stage_run_id == s.c.id))
        )
        .where(
            s.c.project_id.in_(scope.project_ids),
            s.c.status == "failed",
            stats.c.ended >= now - timedelta(days=args.days),
            stats.c.ended <= now,
        )
    )
    if args.project_id is not None:
        query = query.where(s.c.project_id == args.project_id)
    if args.role is not None:
        query = query.where(
            s.c.stage_id.in_(tuple(k for k, v in registry.stages.items() if v.role == args.role))
        )
    records = conn.execute(
        query.order_by(stats.c.ended.desc(), s.c.project_id, s.c.id).limit(MAX_ROWS + 1)
    ).all()
    return ToolResult(
        name="list_failures",
        columns=(
            "key",
            "project_id",
            "project",
            "stage",
            "role",
            "run_number",
            "reason_code",
            "attempts",
            "ended",
        ),
        rows=tuple(
            (
                x.key,
                x.project_id,
                _masked(x.name),
                x.stage_id,
                registry.stages[x.stage_id].role if x.stage_id in registry.stages else None,
                x.run_no,
                x.reason,
                x.attempts,
                x.ended.isoformat(),
            )
            for x in records[:MAX_ROWS]
        ),
        sources=tuple(
            Source(kind="stage_run", project_id=x.project_id, source_id=x.id) for x in records[:MAX_ROWS]
        ),
        more=len(records) > MAX_ROWS,
        as_of=now,
    )


def get_run(
    conn: Connection,
    scope: Scope,
    args: GetRunArgs,
    now: datetime | None = None,
    data_dir: Path | None = None,
) -> ToolResult:
    now = now or datetime.now(UTC)
    s, a, r, p, u = t.stage_run, t.attempt, t.request, t.project, t.usage_record
    total = cast(u.c.payload["input_total"].astext, BigInteger) + cast(
        u.c.payload["output_total"].astext, BigInteger
    )
    usage = (
        select(
            case(
                (
                    func.bool_and(
                        func.coalesce(
                            and_(u.c.payload["total_status"].astext == "complete", total.is_not(None)), False
                        )
                    ),
                    func.sum(total),
                ),
                else_=None,
            )
        )
        .where(u.c.project_id == a.c.project_id, u.c.attempt_id == a.c.id)
        .correlate(a)
        .scalar_subquery()
    )
    query = (
        select(
            a.c.id,
            a.c.project_id,
            r.c.key,
            p.c.name,
            s.c.id.label("run_id"),
            s.c.stage_id,
            a.c.generation,
            a.c.cli,
            a.c.model,
            a.c.outcome,
            a.c.error_kind,
            a.c.executor,
            a.c.started_at,
            a.c.ended_at,
            usage.label("tokens"),
        )
        .select_from(
            a.join(s, and_(s.c.project_id == a.c.project_id, s.c.id == a.c.stage_run_id))
            .join(r, and_(r.c.project_id == s.c.project_id, r.c.id == s.c.request_id))
            .join(p, p.c.id == r.c.project_id)
        )
        .where(a.c.project_id.in_(scope.project_ids), r.c.key == args.key, s.c.run_no == args.run_no)
    )
    if args.project_id is not None:
        query = query.where(a.c.project_id == args.project_id)
    if args.stage is not None:
        query = query.where(s.c.stage_id == args.stage)
    records = conn.execute(
        query.order_by(a.c.started_at.desc(), a.c.project_id, a.c.id).limit(MAX_ROWS + 1)
    ).all()
    shown = records[:MAX_ROWS]
    sources = [Source(kind="attempt", project_id=x.project_id, source_id=x.id) for x in shown]
    result_text = None
    failed = next((x for x in shown if x.outcome == "failed"), None)
    if args.log and failed is not None and data_dir is not None:
        o = t.tool_output
        blob = conn.execute(
            select(o.c.sha256, o.c.size_bytes)
            .where(
                o.c.project_id.in_(scope.project_ids),
                o.c.project_id == failed.project_id,
                o.c.attempt_id == failed.id,
            )
            .order_by(o.c.created_at.desc(), o.c.sha256.desc())
            .limit(1)
        ).first()
        if blob is not None and blob.size_bytes <= 10485760:
            try:
                with BlobStore(data_dir).open(blob.sha256) as handle:
                    raw = handle.read(blob.size_bytes + 1)
                if len(raw) == blob.size_bytes and hashlib.sha256(raw).hexdigest() == blob.sha256:
                    result_text = mask_secrets(raw).decode("utf-8", "replace")
                    if len(result_text) > MAX_LOG:
                        # Lỗi thường nằm ở cuối log, nên giữ phần đuôi dài hơn phần đầu.
                        tail = MAX_LOG - HEAD - len(CUT)
                        result_text = result_text[:HEAD] + CUT + result_text[-tail:]
            except (ArtifactError, OSError, ValueError):
                pass
    return ToolResult(
        name="get_run",
        columns=(
            "key",
            "project_id",
            "project",
            "stage",
            "number",
            "cli",
            "model",
            "outcome",
            "reason_code",
            "tokens",
            "simulated",
            "started",
            "ended",
        ),
        rows=tuple(
            (
                x.key,
                x.project_id,
                _masked(x.name),
                x.stage_id,
                x.generation,
                x.cli,
                x.model,
                x.outcome,
                x.error_kind,
                x.tokens,
                x.executor == "simulated" if x.executor in ("real", "simulated") else None,
                x.started_at.isoformat(),
                x.ended_at.isoformat() if x.ended_at else None,
            )
            for x in shown
        ),
        text=result_text,
        sources=tuple(sorted(sources)),
        more=len(records) > MAX_ROWS,
        as_of=now,
    )
