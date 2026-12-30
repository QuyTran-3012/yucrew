"""Xét lịch sử request trước khi chạy bước rút kinh nghiệm."""

from sqlalchemy import Connection, exists, func, select

from aegisflow.db import tables as t


def has_something_to_learn(conn: Connection, project_id: str, request_id: str) -> bool:
    conditions = (
        select(t.attempt.c.id)
        .join(
            t.stage_run,
            (t.stage_run.c.project_id == t.attempt.c.project_id)
            & (t.stage_run.c.id == t.attempt.c.stage_run_id),
        )
        .where(
            t.attempt.c.project_id == project_id,
            t.attempt.c.request_id == request_id,
            t.attempt.c.error_kind.is_not(None),
            t.attempt.c.error_kind.not_in(("quota", "auth")),
            t.stage_run.c.status != "cancelled",
        ),
        select(t.approval.c.id).where(
            t.approval.c.project_id == project_id,
            t.approval.c.request_id == request_id,
            t.approval.c.decision == "rejected",
        ),
        select(t.design_thread.c.id).where(
            t.design_thread.c.project_id == project_id, t.design_thread.c.request_id == request_id
        ),
        select(t.artifact.c.id).where(
            t.artifact.c.project_id == project_id,
            t.artifact.c.request_id == request_id,
            t.artifact.c.kind == "review",
            (t.artifact.c.content.is_(None))
            | (func.coalesce(func.jsonb_array_length(t.artifact.c.content["follow_up"]), 0) > 0)
            | (func.coalesce(func.jsonb_array_length(t.artifact.c.content["must_fix"]), 0) > 0),
        ),
    )
    return any(conn.scalar(select(exists(query))) for query in conditions)
