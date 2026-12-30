"""Chạy migration Alembic trên một kết nối có sẵn và mô tả schema thu được."""

from contextlib import nullcontext
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy import Connection, text

from aegisflow.contracts.base import Contract

_CONSTRAINTS = text(
    r"""
    SELECT conrelid::regclass::text || ' ' || conname || ' ' || pg_get_constraintdef(oid)
    FROM pg_constraint
    WHERE connamespace = current_schema()::regnamespace AND conrelid <> 0
      AND conrelid::regclass::text <> 'alembic_version'
      AND conrelid::regclass::text NOT LIKE 'procrastinate\_%' ESCAPE '\'
    UNION ALL
    SELECT indexdef FROM pg_indexes
    WHERE schemaname = current_schema() AND tablename <> 'alembic_version'
      AND tablename NOT LIKE 'procrastinate\_%' ESCAPE '\'
    """
)
_TABLES = text(
    r"""
    SELECT tablename FROM pg_tables
    WHERE schemaname = current_schema() AND tablename <> 'alembic_version'
      AND tablename NOT LIKE 'procrastinate\_%' ESCAPE '\'
    """
)


class SchemaReport(Contract):
    revision: str
    tables: tuple[str, ...]
    constraints: tuple[str, ...]


def alembic_config(connection: Connection) -> Config:
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    config.attributes["connection"] = connection
    return config


def schema_report(connection: Connection) -> SchemaReport:
    return SchemaReport(
        revision=MigrationContext.configure(connection).get_current_revision() or "base",
        tables=tuple(sorted(connection.scalars(_TABLES))),
        constraints=tuple(sorted(connection.scalars(_CONSTRAINTS))),
    )


def migrate(connection: Connection, target_revision: str = "head") -> SchemaReport:
    """Nâng schema. Nếu người gọi đã mở giao dịch thì họ commit, nếu chưa thì hàm này commit."""
    with nullcontext() if connection.in_transaction() else connection.begin():
        command.upgrade(alembic_config(connection), target_revision)
        return schema_report(connection)
