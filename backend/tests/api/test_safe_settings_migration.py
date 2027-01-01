from sqlalchemy import inspect, text


def test_safe_settings_table_has_fixed_keys_and_downgrades_with_rows(engine, db):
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


def test_password_login_migration_up_and_down_with_row(engine):
    from alembic import command

    from aegisflow.db.migrate import alembic_config

    with engine.begin() as conn:
        command.downgrade(alembic_config(conn), "0041_skill_community")
        assert "passwordless" not in {c["name"] for c in inspect(conn).get_columns("session")}
        command.upgrade(alembic_config(conn), "head")
        assert "passwordless" in {c["name"] for c in inspect(conn).get_columns("session")}
        conn.execute(
            text(
                "INSERT INTO safe_setting (key, value, revision, changed_by) "
                "VALUES ('password_login', '{\"required\": false}', 1, 'owner')"
            )
        )
        conn.execute(text("INSERT INTO actor (id, kind, name) VALUES ('migration-owner', 'owner', 'owner')"))
        conn.execute(
            text(
                "INSERT INTO session (token_sha256, actor_id, expires_at, passwordless) "
                "VALUES ('migration-token', 'migration-owner', now() + interval '1 day', true)"
            )
        )
        command.downgrade(alembic_config(conn), "0041_skill_community")
        assert conn.scalar(text("SELECT count(*) FROM safe_setting WHERE key = 'password_login'")) == 0
        assert conn.scalar(
            text("SELECT revoked_at IS NOT NULL FROM session WHERE token_sha256 = 'migration-token'")
        )
        command.upgrade(alembic_config(conn), "head")
