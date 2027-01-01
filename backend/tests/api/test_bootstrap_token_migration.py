from alembic import command
from sqlalchemy import text

from aegisflow.db.migrate import alembic_config


def test_bootstrap_token_migration_round_trip_keeps_project_draft(engine, db):
    with engine.begin() as conn:
        command.downgrade(alembic_config(conn), "0046_setup_pages")
        conn.execute(text("INSERT INTO project (id,name) VALUES ('project','Project')"))
        conn.execute(
            text(
                "INSERT INTO github_token_draft "
                "(id,project_id,profile_ref,state,can_read,can_push,can_open_pr) "
                "VALUES ('project-draft','project','default','saved',true,true,true)"
            )
        )
        command.upgrade(alembic_config(conn), "0047_bootstrap_token")
        conn.execute(
            text(
                "INSERT INTO github_token_draft "
                "(id,project_id,profile_ref,purpose,state,can_read,can_push,can_open_pr) "
                "VALUES ('bootstrap-draft',NULL,'bootstrap','bootstrap_save','saved',true,false,false)"
            )
        )
        command.downgrade(alembic_config(conn), "0046_setup_pages")
        assert conn.execute(
            text("SELECT project_id,profile_ref,purpose FROM github_token_draft WHERE id='project-draft'")
        ).one() == ("project", "default", "save")
        assert conn.scalar(text("SELECT count(*) FROM github_token_draft WHERE id='bootstrap-draft'")) == 0
        command.upgrade(alembic_config(conn), "0047_bootstrap_token")
        assert conn.scalar(text("SELECT count(*) FROM github_token_draft WHERE id='project-draft'")) == 1
        assert conn.scalar(text("SELECT count(*) FROM bootstrap_token")) == 0
