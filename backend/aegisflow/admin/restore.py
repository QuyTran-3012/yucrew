"""Khôi phục bundle và điều khiển trạng thái dịch vụ."""

import os
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, Engine, case, insert, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from aegisflow.admin.backup import (
    copy_blob_verified,
    run_tool,
    safe_database_url,
    schema_head,
    verify_backup,
)
from aegisflow.admin.owner import OwnerError
from aegisflow.api.blobs import BlobStore, blob_references
from aegisflow.api.sessions import revoke, utcnow
from aegisflow.contracts.entities import RequestStatus
from aegisflow.db.engine import make_engine
from aegisflow.db.tables import (
    audit_log,
    code_graph,
    external_operation,
    pr_check,
    repository_binding,
    request,
    service_state,
)
from aegisflow.settings import Settings


class RestoreError(RuntimeError):
    code = "restore_failed"


def requeue_restored_graphs(connection: Connection) -> None:
    enabled = (
        select(repository_binding.c.id)
        .where(
            repository_binding.c.project_id == code_graph.c.project_id,
            repository_binding.c.id == code_graph.c.repository_id,
            repository_binding.c.code_map.is_(True),
            repository_binding.c.archived_at.is_(None),
        )
        .exists()
    )
    connection.execute(
        update(code_graph).values(
            state=case((enabled, "queued"), else_="failed"),
            attempts=0,
            error_code=case((enabled, None), else_="code_map_disabled"),
            lease_owner=None,
            lease_expires_at=None,
            retry_at=None,
            ready_at=None,
            fence=code_graph.c.fence + 1,
        )
    )


class SchemaRevisionMismatch(RestoreError):
    code = "schema_revision_mismatch"

    def __init__(self, bundle_revision: str | None, current_revision: str):
        super().__init__(self.code)
        self.bundle_revision = bundle_revision
        self.current_revision = current_revision


def _restore_dump(bundle: Path, database_url: str) -> None:
    safe_url, url = safe_database_url(database_url)
    command = [
        "pg_restore",
        "--exit-on-error",
        "--single-transaction",
        "--no-owner",
        "--dbname",
        safe_url,
        str(bundle / "database.dump"),
    ]
    if not run_tool(command, url, pgoptions="-c default_transaction_read_only=off"):
        raise RestoreError("pg_restore failed")


def _empty_database(engine: Engine) -> None:
    with engine.connect() as connection:
        tables = (
            connection.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'"))
            .scalars()
            .all()
        )
    if tables:
        raise RestoreError("restore target database is not empty")


def restore(bundle: Path, database_url: str, data_dir: Path) -> None:
    report = verify_backup(bundle)
    if not report.ok:
        raise RestoreError("restore verification failed")
    current_revision = schema_head()
    if report.schema_revision != current_revision:
        raise SchemaRevisionMismatch(report.schema_revision, current_revision)
    if data_dir.exists() and any(data_dir.iterdir()):
        raise RestoreError("restore data directory is not empty")
    engine = make_engine(database_url)
    try:
        _empty_database(engine)
        database = engine.url.database
        if database is None:
            raise RestoreError("missing database name")
        quoted = engine.dialect.identifier_preparer.quote(database)
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.execute(text(f"ALTER DATABASE {quoted} SET default_transaction_read_only = on"))
        engine.dispose()
        _restore_dump(bundle, database_url)
        with engine.begin() as connection:
            connection.execute(text("SET TRANSACTION READ WRITE"))
            requeue_restored_graphs(connection)
            connection.execute(
                pg_insert(service_state)
                .values(singleton=True, paused=True, pause_reason="restored")
                .on_conflict_do_update(
                    index_elements=[service_state.c.singleton],
                    set_={"paused": True, "pause_reason": "restored"},
                )
            )
            now = utcnow()
            from aegisflow.runtime.accounts import invalidate_restored_accounts

            invalidate_restored_accounts(connection)
            from aegisflow.delivery.github_token import invalidate_restored_tokens

            invalidate_restored_tokens(connection)
            revoke(connection, now)
            connection.execute(
                insert(audit_log).values(
                    actor_id=None,
                    project_id=None,
                    action="backup.restore",
                    detail={"bundle": bundle.name},
                    at=now,
                )
            )
            rows = blob_references(connection)
        data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        data_dir.chmod(0o700)
        copied: set[str] = set()
        for row in rows:
            if row["blob_sha256"] in copied:
                continue
            source = bundle / "blobs" / "sha256" / row["blob_sha256"][:2] / row["blob_sha256"]
            if not source.is_file():
                raise RestoreError("restore blob is missing")
            copy_blob_verified(
                BlobStore(bundle / "blobs"),
                row["blob_sha256"],
                data_dir / "sha256" / row["blob_sha256"][:2] / row["blob_sha256"],
                row["size_bytes"],
            )
            copied.add(row["blob_sha256"])
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.execute(text("SET default_transaction_read_only = off"))
            connection.execute(text(f"ALTER DATABASE {quoted} RESET default_transaction_read_only"))
    except RestoreError:
        raise
    except Exception as error:
        raise RestoreError("restore failed") from error
    finally:
        engine.dispose()


_FINISHED = (RequestStatus.MERGED, RequestStatus.CANCELLED)


def reconciliation_hook(connection: Connection) -> bool:
    """K09 sẽ thay điểm nối này bằng đối soát provider."""
    if (
        connection.scalar(
            select(external_operation.c.id)
            .where(external_operation.c.status.in_(("intended", "unknown")))
            .limit(1)
        )
        is not None
    ):
        return False
    confirmed = (
        select(external_operation.c.id)
        .where(
            external_operation.c.project_id == request.c.project_id,
            external_operation.c.request_id == request.c.id,
            external_operation.c.status == "confirmed",
        )
        .exists()
    )
    check_exists = (
        select(pr_check.c.id)
        .where(pr_check.c.project_id == request.c.project_id, pr_check.c.request_id == request.c.id)
        .exists()
    )
    return (
        connection.scalar(
            select(request.c.id)
            .where(
                request.c.status.not_in(_FINISHED),
                ~confirmed,
                or_(
                    request.c.status == RequestStatus.PR_OPEN,
                    request.c.previous_status == RequestStatus.PR_OPEN,
                    check_exists,
                ),
            )
            .limit(1)
        )
        is None
    )


def resume_service(
    engine: Engine,
    settings: Settings,
    data_dir: Path,
    *,
    github_checked: bool = False,
    actor_id: str | None = None,
) -> None:
    """Mở lại việc nhận request.

    Sau khôi phục, GitHub có thể đã đi trước dữ liệu. Request có PR hay thao tác dở thì chủ hệ thống phải xem
    GitHub rồi xác nhận bằng `github_checked`. Tạm dừng thường không làm dữ liệu lùi lại nên không cần.
    """
    with engine.begin() as connection:
        resume_service_in_connection(
            connection, settings, data_dir, github_checked=github_checked, actor_id=actor_id
        )


def resume_service_in_connection(
    connection: Connection,
    settings: Settings,
    data_dir: Path,
    *,
    github_checked: bool = False,
    actor_id: str | None = None,
    command_key: str | None = None,
    fingerprint: str | None = None,
) -> None:
    """Kiểm tra dữ liệu sau khôi phục và mở dịch vụ trong giao dịch của bên gọi."""
    store = BlobStore(data_dir)
    for row in blob_references(connection):
        path = data_dir / "sha256" / row["blob_sha256"][:2] / row["blob_sha256"]
        if (
            not path.is_file()
            or (row["size_bytes"] is not None and path.stat().st_size != row["size_bytes"])
            or not store.verify(row["blob_sha256"])
        ):
            raise OwnerError(1, "missing_blob")
    if (
        settings.key_file is None
        or not settings.key_file.is_file()
        or not os.access(settings.key_file, os.R_OK)
    ):
        raise OwnerError(1, "key_file_unreadable")
    restored = (
        connection.scalar(select(service_state.c.pause_reason).where(service_state.c.singleton.is_(True)))
        == "restored"
    )
    if restored and not github_checked and reconciliation_hook(connection) is not True:
        raise OwnerError(1, "reconciliation_required")
    connection.execute(
        update(service_state)
        .where(service_state.c.singleton.is_(True))
        .values(paused=False, pause_reason=None)
    )
    detail: dict[str, Any] = {"githubChecked": github_checked}
    if command_key is not None and fingerprint is not None:
        detail.update(commandKey=command_key, fingerprint=fingerprint, response={"resumed": True})
    connection.execute(
        insert(audit_log).values(
            actor_id=actor_id,
            project_id=None,
            action="service.resume",
            detail=detail,
        )
    )
