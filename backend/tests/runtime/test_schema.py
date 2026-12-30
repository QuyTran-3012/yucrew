from alembic import command
from sqlalchemy import text

from aegisflow.db import tables
from aegisflow.db.migrate import alembic_config, migrate
from tests.api.conftest import *  # noqa: F403


def test_runtime_tables_exist_and_attempt_is_project_scoped():
    assert set(("runtime_profile", "runtime_account", "runtime_attempt", "runtime_probe")) <= set(
        tables.metadata.tables
    )
    assert set(tables.runtime_attempt.primary_key.columns.keys()) == {"project_id", "attempt_id"}
    assert "credential" not in tables.runtime_account.c


def test_upgrade_and_downgrade_preserve_existing_rows(engine):
    with engine.begin() as conn:
        conn.execute(text("CREATE SCHEMA runtime_upgrade"))
        conn.execute(text("SET LOCAL search_path TO runtime_upgrade"))
        migrate(conn, "0003_budget")
        conn.execute(text("INSERT INTO project (id, name) VALUES ('p', 'Project')"))
        before = conn.execute(text("SELECT * FROM project")).all()
        migrate(conn, "0004_runtime")
        assert conn.execute(text("SELECT * FROM project")).all() == before
        command.downgrade(alembic_config(conn), "0003_budget")
        assert conn.execute(text("SELECT * FROM project")).all() == before
        assert conn.scalar(text("SELECT to_regclass('runtime_profile')")) is None
        assert conn.scalar(text("SELECT to_regclass('runtime_probe')")) is None
        migrate(conn, "0004_runtime")
        assert conn.scalar(text("SELECT to_regclass('runtime_probe')")) is not None
        conn.execute(text("SET LOCAL search_path TO public"))
        conn.execute(text("DROP SCHEMA runtime_upgrade CASCADE"))
