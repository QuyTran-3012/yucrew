"""Hoàn tất thao tác repository trong giao dịch của worker."""

from datetime import datetime

from sqlalchemy import Connection, select, update
from sqlalchemy.exc import IntegrityError

from aegisflow.api.decisions import change
from aegisflow.contracts.base import Contract, GitSha, Id
from aegisflow.contracts.repositories import RepositoryPermissions
from aegisflow.db.tables import repository_binding as binding
from aegisflow.db.tables import repository_operation as operation
from aegisflow.events import append_event
from aegisflow.orchestration.code_graph import queue


class GitResult(Contract):
    ok: bool
    error_code: Id | None = None
    github_repo_id: int | None = None
    remote_sha: GitSha | None = None
    permissions: RepositoryPermissions | None = None


def complete_operation(
    conn: Connection,
    project_id: str,
    operation_id: str,
    result: GitResult,
    *,
    now: datetime,
    simulated: bool = False,
) -> None:
    repository_id = conn.scalar(
        select(operation.c.repository_id).where(
            operation.c.project_id == project_id, operation.c.id == operation_id
        )
    )
    if repository_id is None:
        raise LookupError("operation not found")
    row = conn.execute(
        select(binding)
        .where(binding.c.project_id == project_id, binding.c.id == repository_id)
        .with_for_update()
    ).one()
    op = conn.execute(
        select(operation)
        .where(operation.c.project_id == project_id, operation.c.id == operation_id)
        .with_for_update()
    ).one()
    if op.status != "running":
        return
    values: dict[str, object] = {}
    error = None
    if op.epoch != row.epoch:
        error = "stale_epoch"
        if row.status in ("checking", "cloning", "syncing"):
            values["status"] = op.previous_status
    else:
        if (
            result.ok
            and result.github_repo_id is not None
            and row.github_repo_id is not None
            and result.github_repo_id != row.github_repo_id
        ):
            error = "repository_identity_changed"
        elif result.ok and result.github_repo_id is not None and row.github_repo_id is None:
            try:
                with conn.begin_nested():
                    conn.execute(
                        update(binding)
                        .where(binding.c.project_id == project_id, binding.c.id == repository_id)
                        .values(github_repo_id=result.github_repo_id)
                    )
            except IntegrityError as exc:
                if (
                    getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
                    != "uq_repository_binding_github"
                ):
                    raise
                error = "repository_already_bound"
        if error:
            # Quyền cũ thuộc về remote khác: xóa để không tạo được request mới.
            values.update(
                status="permission_denied",
                error_code=error,
                permissions={"can_read": None, "can_push": None, "can_open_pr": None},
                permission_revision=row.permission_revision + 1,
                epoch=row.epoch + 1,
            )
        else:
            if result.permissions is not None:
                values.update(
                    permissions=result.permissions.model_dump(),
                    checked_at=now,
                    check_source="simulated" if simulated else "worker",
                    permission_revision=row.permission_revision + 1,
                )
            if result.permissions is not None and result.permissions.can_read is False:
                error = "read_required"
                values.update(status="permission_denied", error_code=error, epoch=row.epoch + 1)
            elif not result.ok or result.permissions is None or result.permissions.can_read is not True:
                # Operation giữ nguyên nhân; binding giữ mã trạng thái mà lệnh enable đọc lại.
                error = result.error_code or op.action.replace("-", "_") + "_failed"
                if op.action == "check-access":
                    values["status"] = op.previous_status
                else:
                    values["status"] = values["error_code"] = f"{op.action}_failed"
            elif op.action == "check-access":
                status = (
                    op.previous_status
                    if op.previous_status in ("clone_failed", "sync_failed")
                    else ("ready" if row.clone_path else "registered")
                )
                values.update(
                    status=status, error_code=status if status in ("clone_failed", "sync_failed") else None
                )
            else:
                values.update(
                    status="ready",
                    error_code=None,
                    remote_sha=result.remote_sha,
                    clone_path=row.clone_path or f"clones/{repository_id}",
                )
                if not simulated and result.remote_sha is not None:
                    values["remote_fetched_at"] = now
                if op.action == "sync":
                    values.update(context_stale=True)
    failed = error is not None
    if values:
        change(conn, binding, row, **values)
    if not failed and values.get("status") == "ready" and result.remote_sha is not None:
        queue(
            conn,
            project_id,
            repository_id,
            result.remote_sha,
            "base_moved" if op.action == "sync" else "connected",
        )
    status = "failed" if failed else "succeeded"
    conn.execute(
        update(operation)
        .where(operation.c.project_id == project_id, operation.c.id == operation_id)
        .values(status=status, error_code=error, retry_eligible=failed, finished_at=now)
    )
    append_event(
        conn,
        project_id,
        "repository",
        {
            "actor": "worker",
            "at": now.isoformat(),
            "action": op.action,
            "repositoryId": repository_id,
            "operationId": operation_id,
            "status": status,
        },
        actor_id=None,
    )
