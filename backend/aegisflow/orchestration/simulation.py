"""Đọc dấu vết rút gọn từ engine."""

from sqlalchemy import and_, select
from sqlalchemy.engine import Connection

from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t


class TraceStep(Contract):
    stage_id: str
    scope: str
    task_key: str | None
    run_no: int
    status: str
    reason: str | None
    generation: int | None
    inputs: tuple[str, ...]
    outputs: tuple[str, ...]


class RunTrace(Contract):
    steps: tuple[TraceStep, ...]


def read_trace(conn: Connection, project_id: str, request_id: str) -> RunTrace:
    rows = conn.execute(
        select(
            t.stage_run,
            t.task.c.key.label("task_key"),
            t.attempt.c.generation,
            t.attempt.c.input_artifact_ids,
            t.attempt.c.output_artifact_ids,
        )
        .select_from(
            t.stage_run.outerjoin(
                t.task,
                and_(t.task.c.project_id == t.stage_run.c.project_id, t.task.c.id == t.stage_run.c.task_id),
            ).outerjoin(
                t.attempt,
                and_(
                    t.attempt.c.project_id == t.stage_run.c.project_id,
                    t.attempt.c.stage_run_id == t.stage_run.c.id,
                ),
            )
        )
        .where(t.stage_run.c.project_id == project_id, t.stage_run.c.request_id == request_id)
        .order_by(t.stage_run.c.seq, t.attempt.c.generation)
    ).all()
    artifacts = conn.execute(
        select(t.artifact.c.id, t.artifact.c.kind, t.stage_run.c.run_no, t.task.c.key)
        .join(
            t.stage_run,
            and_(
                t.stage_run.c.project_id == t.artifact.c.project_id,
                t.stage_run.c.id == t.artifact.c.stage_run_id,
            ),
        )
        .outerjoin(
            t.task,
            and_(t.task.c.project_id == t.stage_run.c.project_id, t.task.c.id == t.stage_run.c.task_id),
        )
        .where(t.artifact.c.project_id == project_id, t.artifact.c.request_id == request_id)
    ).all()
    labels = {
        a.id: f"{a.kind}{'#' + a.key if a.key else ''}{'@' + str(a.run_no) if a.run_no != 1 else ''}"
        for a in artifacts
    }
    return RunTrace(
        steps=tuple(
            TraceStep(
                stage_id=r.stage_id,
                scope=r.scope,
                task_key=r.task_key,
                run_no=r.run_no,
                status=r.status,
                reason=r.reason,
                generation=r.generation,
                inputs=tuple(labels[x] for x in (r.input_artifact_ids or ())),
                outputs=tuple(labels[x] for x in (r.output_artifact_ids or ())),
            )
            for r in rows
        )
    )
