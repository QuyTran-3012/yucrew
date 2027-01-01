"""Test helper that searches every application table for a runtime test secret."""

from sqlalchemy import Engine, inspect, select

from aegisflow.db.tables import metadata


def database_rows(engine: Engine) -> str:
    present = set(inspect(engine).get_table_names())
    with engine.connect() as conn:
        return "\n".join(
            repr(conn.execute(select(table)).all())
            for table in metadata.sorted_tables
            if table.name in present
        )
