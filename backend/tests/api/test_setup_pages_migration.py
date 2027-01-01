import pytest
from alembic import command
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from aegisflow.db.migrate import alembic_config


def test_setup_upgrade_downgrade_preserves_old_rows(engine, db):
    with engine.begin() as conn:
        command.downgrade(alembic_config(conn), "0044_code_map_settings")
        conn.execute(
            text(
                "INSERT INTO safe_setting (key,value,revision,changed_by) VALUES "
                "('dependencies','\"on\"',3,'owner')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO system_command "
                "(id,action,input,idempotency_key,asked_by,asked_at,state,revision) "
                "VALUES ('old','check','{}','old','owner',now(),'done',1)"
            )
        )
        command.upgrade(alembic_config(conn), "head")
        assert "settings_applied" in inspect(conn).get_table_names()
        for key in ("execution", "github", "merge", "bootstrap"):
            conn.execute(
                text(
                    "INSERT INTO safe_setting (key,value,revision,changed_by) VALUES "
                    "(:key,'\"off\"',4,'owner')"
                ),
                {"key": key},
            )
        for action in ("certify", "backup", "backup_check"):
            conn.execute(
                text(
                    "INSERT INTO system_command "
                    "(id,action,input,idempotency_key,asked_by,asked_at,state,revision) "
                    "VALUES (:action,:action,'{}',:action,'owner',now(),'done',1)"
                ),
                {"action": action},
            )
        conn.execute(
            text("INSERT INTO settings_applied(service,revision,applied_at) VALUES ('worker',4,now())")
        )
        for service, revision in (("unknown", 1), ("api", -1)):
            with pytest.raises(IntegrityError), conn.begin_nested():
                conn.execute(
                    text(
                        "INSERT INTO settings_applied(service,revision,applied_at) VALUES "
                        "(:service,:revision,now())"
                    ),
                    {"service": service, "revision": revision},
                )
        command.downgrade(alembic_config(conn), "0044_code_map_settings")
        assert "settings_applied" not in inspect(conn).get_table_names()
        assert conn.scalar(text("SELECT count(*) FROM safe_setting")) == 1
        assert conn.scalar(text("SELECT revision FROM safe_setting WHERE key='dependencies'")) == 3
        assert conn.scalar(text("SELECT count(*) FROM system_command")) == 1
        command.upgrade(alembic_config(conn), "head")
