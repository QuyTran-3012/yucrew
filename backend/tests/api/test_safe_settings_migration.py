from sqlalchemy import inspect, text


def test_safe_settings_table_has_fixed_keys_and_downgrades_with_rows(engine):
    from alembic import command

    from aegisflow.db.migrate import alembic_config

    with engine.begin() as conn:
        assert "safe_setting" in inspect(conn).get_table_names()
        conn.execute(
            text(
                "INSERT INTO safe_setting (key, value, revision, changed_by) "
                "VALUES ('timezone', '\"UTC\"', 1, 'owner')"
            )
        )
        command.downgrade(alembic_config(conn), "0027_base_refresh")
        assert "safe_setting" not in inspect(conn).get_table_names()
        command.upgrade(alembic_config(conn), "head")


def test_setting_table_rejects_unknown_key_and_invalid_revision(engine):
    import pytest
    from sqlalchemy.exc import IntegrityError

    with engine.begin() as conn:
        for key, revision in (("unknown", 1), ("timezone", 0)):
            with pytest.raises(IntegrityError), conn.begin_nested():
                conn.execute(
                    text(
                        "INSERT INTO safe_setting (key, value, revision, changed_by) "
                        "VALUES (:key, '\"UTC\"', :revision, 'owner')"
                    ),
                    {"key": key, "revision": revision},
                )
