"""Các phép đọc dữ liệu Manager."""

from datetime import UTC, datetime

from sqlalchemy import Connection, or_, select

from aegisflow.api.errors import ApiError
from aegisflow.api.evaluations import _compared
from aegisflow.ask_manager.access import Scope, require_owner
from aegisflow.ask_manager.sources import Source
from aegisflow.ask_manager.tool_types import MAX_ROWS, ToolResult
from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t
from aegisflow.evaluation import pointer


class EvaluationsArgs(Contract):
    left: str | None = None
    right: str | None = None


def evaluations(
    conn: Connection, scope: Scope, args: EvaluationsArgs, now: datetime | None = None
) -> ToolResult:
    require_owner(scope)
    now = now or datetime.now(UTC)
    run = t.evaluation_run
    left = args.left or pointer.active_version(conn)
    if left is None:
        raise ApiError(404, "not_found", "Evaluation version unavailable")
    allowed = or_(run.c.project_id.is_(None), run.c.project_id.in_(scope.project_ids))
    right = args.right or conn.scalar(
        select(run.c.subject_version)
        .where(allowed, run.c.subject_version != left)
        .order_by(run.c.recorded_at.desc(), run.c.seq.desc())
        .limit(1)
    )
    if right is None:
        raise ApiError(404, "not_found", "Evaluation version unavailable")
    records = conn.execute(
        select(run)
        .where(allowed, run.c.subject_version.in_((left, right)))
        .order_by(run.c.recorded_at.desc(), run.c.seq.desc())
    ).all()
    sides: dict[str, dict[tuple[str, str, str], object]] = {left: {}, right: {}}
    for row in records:
        key = (row.evidence_kind, row.case_id, row.case_version)
        sides[row.subject_version].setdefault(key, row)
    if not sides[left] or not sides[right]:
        raise ApiError(404, "not_found", "Evaluation version unavailable")
    keys = sorted(sides[left].keys() | sides[right].keys())
    rows = []
    sources = set()
    for key in keys[:MAX_ROWS]:
        a, b = sides[left].get(key), sides[right].get(key)
        item = _compared((key[1], key[2]), a, b)  # type: ignore[arg-type]
        rows.append(
            (
                key[0],
                item.id,
                item.version,
                item.split,
                item.left.verdict if item.left else None,
                item.right.verdict if item.right else None,
                item.better if item.split != "holdout" else None,
                ", ".join(item.exclusionReasons) or None,
                item.tokenDifference.value,
            )
        )
        for record in (a, b):
            if record is not None:
                sources.add(Source(kind="evaluation", project_id=record.project_id, source_id=record.id))  # type: ignore[attr-defined]
    return ToolResult(
        name="evaluations",
        columns=("kind", "id", "version", "split", "left", "right", "better", "reasons", "token_difference"),
        rows=tuple(rows),
        text=f"Compared cases: {len(keys)}",
        more=len(keys) > MAX_ROWS,
        sources=tuple(sorted(sources)),
        as_of=now,
    )
