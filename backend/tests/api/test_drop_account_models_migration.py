import pytest
from alembic import command
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from aegisflow.db.migrate import alembic_config


def test_drop_account_models_upgrade_down_with_rows(engine, db):
    with engine.begin() as conn:
        command.downgrade(alembic_config(conn), "0031_assignments")
        conn.execute(
            text(
                "INSERT INTO runtime_account (id,provider,label,status,cheap_model,strong_model) "
                "VALUES ('old','openai','Old','active','one','two')"
            )
        )
        conn.execute(text("INSERT INTO actor (id,kind,name) VALUES ('migration-owner','owner','Owner')"))
        conn.execute(
            text(
                "INSERT INTO runtime_account_draft "
                "(id,owner_id,account_id,purpose,fingerprint,form,credential_version,expires_at) "
                "VALUES ('migration-draft','migration-owner','old','check','fingerprint',"
                '\'{"cheap_model":"one","strong_model":"two"}\', \'1\', now()+interval \'5 minutes\')'
            )
        )
        conn.execute(
            text("INSERT INTO runtime_account_model (account_id,model,allowed) VALUES ('old','one',true)")
        )
        command.upgrade(alembic_config(conn), "head")
        form = conn.scalar(text("SELECT form FROM runtime_account_draft WHERE id='migration-draft'"))
        assert set(form["models"]) == {"one", "two"} and "cheap_model" not in form
        assert conn.scalar(text("SELECT allowed FROM runtime_account_model WHERE account_id='old'"))
        with pytest.raises(IntegrityError, match="draft_binding_immutable"), conn.begin_nested():
            conn.execute(text("UPDATE runtime_account_draft SET form='{}' WHERE id='migration-draft'"))
        assert not {"cheap_model", "strong_model"} & {
            c["name"] for c in inspect(conn).get_columns("runtime_account")
        }
        command.downgrade(alembic_config(conn), "0031_assignments")
        assert conn.execute(
            text("SELECT cheap_model,strong_model FROM runtime_account WHERE id='old'")
        ).one() == (None, None)
        assert conn.scalar(text("SELECT form FROM runtime_account_draft WHERE id='migration-draft'")) == {
            "cheap_model": None,
            "strong_model": None,
        }
        command.upgrade(alembic_config(conn), "head")
