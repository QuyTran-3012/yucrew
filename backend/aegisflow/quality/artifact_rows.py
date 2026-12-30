"""Truy vấn artifact dùng cho khóa và báo cáo."""

from sqlalchemy import Connection, select

from aegisflow.contracts.artifacts import Verify
from aegisflow.db import tables as t
from aegisflow.manager.plan_approval import inherited_versions
from aegisflow.quality.criteria import VerifyRecord


def artifact_rows(conn: Connection, request, kinds: tuple[str, ...]):
    return conn.execute(
        select(t.artifact, t.task.c.key.label("task_key"), t.stage_run.c.status, t.stage_run.c.plan_version)
        .join(
            t.stage_run,
            (t.stage_run.c.project_id == t.artifact.c.project_id)
            & (t.stage_run.c.id == t.artifact.c.stage_run_id),
        )
        .outerjoin(
            t.task, (t.task.c.project_id == t.stage_run.c.project_id) & (t.task.c.id == t.stage_run.c.task_id)
        )
        .where(
            t.artifact.c.project_id == request.project_id,
            t.artifact.c.request_id == request.id,
            t.artifact.c.content.is_not(None),
            t.artifact.c.kind.in_(kinds),
            t.stage_run.c.status != "failed",
            t.stage_run.c.reason.is_distinct_from("superseded"),
        )
        .order_by(t.artifact.c.created_at, t.artifact.c.revision, t.artifact.c.id)
    )


def latest_artifacts(conn: Connection, request, plan):
    """Giữ head của từng hàng; chỉ lấy verify task đã nhận trong plan hiện tại."""
    rows = artifact_rows(conn, request, ("verify", "security", "design_check", "browser_qa"))
    latest, tasks = {}, {}
    keys = {task.key for task in plan.tasks}
    versions = inherited_versions(conn, request.project_id, request.id, plan.version)
    for row in rows:
        if row.kind == "browser_qa" and row.head_sha != request.head_sha:
            continue
        if row.kind == "verify" and row.scope == "task":
            if row.status == "succeeded" and row.plan_version in versions and row.task_key in keys:
                tasks[row.task_key] = VerifyRecord(
                    artifact_id=row.id, verify=Verify.model_validate(row.content), task_key=row.task_key
                )
        elif row.kind != "verify" or row.content["scope"] == "request":
            latest[row.kind] = row
    return latest, tuple(tasks[key] for key in sorted(tasks))


def verify_record(row, head_sha: str) -> VerifyRecord:
    verified = Verify.model_validate(row.content)
    if row.head_sha != head_sha:
        verified = verified.model_copy(update={"head_sha": row.head_sha})
    return VerifyRecord(artifact_id=row.id, verify=verified)
