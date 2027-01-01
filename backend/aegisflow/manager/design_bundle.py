"""Snapshot the design artifacts that were presented at a plan gate."""

from hashlib import sha256

from sqlalchemy import Connection, select, tuple_

from aegisflow.contracts.artifacts import SystemDesign
from aegisflow.contracts.base import canonical_json
from aegisflow.db import tables as t


def bundles(
    conn: Connection, keys: tuple[tuple[str, str], ...]
) -> dict[tuple[str, str], dict[str, str | None]]:
    result: dict[tuple[str, str], dict[str, str | None]] = {}
    if not keys:
        return result
    for row in conn.execute(
        select(t.request.c.project_id, t.request.c.id, t.request.c.design_review_state).where(
            tuple_(t.request.c.project_id, t.request.c.id).in_(keys)
        )
    ):
        result[row.project_id, row.id] = {"review_state": row.design_review_state}
    rows = conn.execute(
        select(
            t.artifact.c.project_id,
            t.artifact.c.request_id,
            t.artifact.c.kind,
            t.artifact.c.sha256,
            t.artifact.c.content,
        )
        .join(
            t.stage_run,
            (t.stage_run.c.project_id == t.artifact.c.project_id)
            & (t.stage_run.c.id == t.artifact.c.stage_run_id),
        )
        .where(
            tuple_(t.artifact.c.project_id, t.artifact.c.request_id).in_(keys),
            t.artifact.c.kind.in_(("system_design", "system_design_review")),
            t.stage_run.c.status == "succeeded",
            t.stage_run.c.reason.is_distinct_from("superseded"),
        )
        .order_by(t.artifact.c.created_at, t.artifact.c.revision, t.artifact.c.id)
    )
    for row in rows:
        key = (row.project_id, row.request_id)
        result.setdefault(key, {"system_design": None, "system_design_review": None})[row.kind] = row.sha256
        result[key][row.kind + "_content"] = sha256(canonical_json(row.content)).hexdigest()
        if row.kind == "system_design_review":
            result[key]["review_design_digest"] = (row.content or {}).get("design_digest")
    return result


def current_designs(
    conn: Connection, keys: tuple[tuple[str, str], ...]
) -> dict[tuple[str, str], SystemDesign]:
    result = {}
    if not keys:
        return result
    rows = conn.execute(
        select(t.artifact.c.project_id, t.artifact.c.request_id, t.artifact.c.content)
        .join(
            t.stage_run,
            (t.stage_run.c.project_id == t.artifact.c.project_id)
            & (t.stage_run.c.id == t.artifact.c.stage_run_id),
        )
        .where(
            tuple_(t.artifact.c.project_id, t.artifact.c.request_id).in_(keys),
            t.artifact.c.kind == "system_design",
            t.stage_run.c.status == "succeeded",
            t.stage_run.c.reason.is_distinct_from("superseded"),
        )
        .order_by(t.artifact.c.created_at, t.artifact.c.revision, t.artifact.c.id)
    )
    for row in rows:
        try:
            result[row.project_id, row.request_id] = SystemDesign.model_validate(row.content)
        except (ValueError, TypeError):
            result.pop((row.project_id, row.request_id), None)
    return result


def current_design(conn: Connection, project_id: str, request_id: str) -> SystemDesign | None:
    return current_designs(conn, ((project_id, request_id),)).get((project_id, request_id))
