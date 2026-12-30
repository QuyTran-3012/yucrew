"""Ghi nhận diễn tập khôi phục backup."""

import os
import stat
from pathlib import Path

from sqlalchemy import Connection, Engine, insert, select, text
from sqlalchemy.exc import SQLAlchemyError

from aegisflow.db.engine import make_engine
from aegisflow.db.tables import audit_log


class RehearsalError(RuntimeError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _read_private_url(path: Path) -> str:
    descriptor = -1
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise RehearsalError("url_file_unsafe")
        value = os.read(descriptor, 16_385)
        if len(value) > 16_384:
            raise RehearsalError("url_file_unsafe")
        url = value.decode("utf-8").strip()
        if not url:
            raise RehearsalError("url_file_unsafe")
        return url
    except RehearsalError:
        raise
    except (OSError, UnicodeError):
        raise RehearsalError("url_file_unsafe") from None
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def _database_identity(connection: Connection) -> tuple[str, str]:
    row = connection.execute(
        text("SELECT system_identifier::text, current_database() FROM pg_control_system()")
    ).one()
    return row[0], row[1]


def record_rehearsal(running_engine: Engine, restored_url_file: Path) -> tuple[bool, str, str]:
    """Ghi nhận lần diễn tập restore vào database đang chạy."""
    restored_url = _read_private_url(restored_url_file)
    try:
        restored_engine = make_engine(restored_url)
    except (SQLAlchemyError, OSError, ValueError):
        raise RehearsalError("database_unreachable") from None
    try:
        try:
            with running_engine.connect() as running:
                running_identity = _database_identity(running)
                running_revision = running.scalar(text("SELECT version_num FROM alembic_version"))
        except (SQLAlchemyError, OSError, TypeError):
            raise RehearsalError("database_unreachable") from None

        try:
            with restored_engine.connect() as restored:
                with restored.begin():
                    restored.execute(text("SET TRANSACTION READ ONLY"))
                    restored_identity = _database_identity(restored)
                    restored_revision = restored.scalar(text("SELECT version_num FROM alembic_version"))
                    source = restored.execute(
                        select(audit_log.c.detail, audit_log.c.at)
                        .where(audit_log.c.action == "backup.restore")
                        .order_by(audit_log.c.at.desc(), audit_log.c.id.desc())
                        .limit(1)
                    ).first()
        except (SQLAlchemyError, OSError, TypeError):
            raise RehearsalError("database_unreachable") from None

        if running_identity == restored_identity:
            raise RehearsalError("same_database")
        if running_revision is None or restored_revision != running_revision:
            raise RehearsalError("revision_mismatch")
        if source is None or not isinstance(source.detail, dict) or not source.detail.get("bundle"):
            raise RehearsalError("restore_not_found")

        bundle = str(source.detail["bundle"])
        restored_at = source.at.isoformat()
        detail = {"bundle": bundle, "restored_at": restored_at, "revision": str(running_revision)}
        try:
            with running_engine.begin() as running:
                existing = running.execute(
                    select(audit_log.c.id).where(
                        audit_log.c.action == "backup.rehearsed",
                        audit_log.c.detail["bundle"].astext == bundle,
                        audit_log.c.detail["restored_at"].astext == restored_at,
                    )
                ).first()
                if existing is not None:
                    return False, bundle, restored_at
                running.execute(
                    insert(audit_log).values(
                        actor_id=None, project_id=None, action="backup.rehearsed", detail=detail
                    )
                )
        except (SQLAlchemyError, OSError):
            raise RehearsalError("database_unreachable") from None
        return True, bundle, restored_at
    finally:
        restored_engine.dispose()
