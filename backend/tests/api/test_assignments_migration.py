from alembic import command
from sqlalchemy import inspect, text

from aegisflow.db.migrate import alembic_config


def test_upgrade_seeds_models_and_downgrades_with_rows(engine, db, make_project, make_request):
    from tests.orchestration.conftest import REGISTRY

    project = make_project("migration")
    request = make_request(project)
    with engine.begin() as conn:
        command.downgrade(alembic_config(conn), "0030_safe_settings")
        conn.execute(
            text(
                "INSERT INTO runtime_account (id, provider, label, status, position, cheap_model) "
                "VALUES ('seed-a','openai','test','active',0,'light'), "
                "('seed-b','openai','test','active',1,'other')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO runtime_account_model (account_id, model, status, source, checked_at, allowed) "
                "VALUES ('seed-a','light','available','check',now(),false), "
                "('seed-b','light','available','check',now(),false)"
            )
        )
        command.upgrade(alembic_config(conn), "head")
        assert conn.execute(text("SELECT cli,tier,model,changed_by FROM automatic_model")).one() == (
            "codex",
            "cheap",
            "light",
            "migration",
        )
        assert conn.scalars(text("SELECT allowed FROM runtime_account_model ORDER BY account_id")).all() == [
            True,
            True,
        ]
        conn.execute(
            text(
                "INSERT INTO assignment (scope,item,level,choices,revision,changed_by) "
                "VALUES ('role','reviewer','','[{\"account_id\":\"seed-a\",\"model\":\"light\"}]',1,'owner')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO logical_step_account "
                "(project_id,request_id,step_index,stage_id,pinned_cli) "
                "VALUES (:project,:request,0,:stage,'codex')"
            ),
            {"project": project, "request": request, "stage": next(iter(REGISTRY.stages))},
        )
        for model in (None, "light", "other"):
            conn.execute(
                text(
                    "INSERT INTO logical_step_account_tried "
                    "(project_id,request_id,step_index,round_no,account_id,model) "
                    "VALUES (:project,:request,0,1,'seed-a',:model)"
                ),
                {"project": project, "request": request, "model": model},
            )
        command.downgrade(alembic_config(conn), "0030_safe_settings")
        assert "assignment" not in inspect(conn).get_table_names()
        assert conn.scalar(text("SELECT count(*) FROM logical_step_account_tried")) == 1
        command.upgrade(alembic_config(conn), "head")
        assert conn.scalars(text("SELECT model FROM logical_step_account_tried")).all() == [None]


def test_assignment_choices_and_counters_are_checked(db):
    import pytest
    from sqlalchemy import insert
    from sqlalchemy.exc import DataError, IntegrityError

    from aegisflow.db import tables as t

    choice = {"account_id": "account", "model": "model"}
    invalid = [
        [],
        [choice] * 21,
        [{}],
        [{"account_id": "account"}],
        [{"account_id": None, "model": "model"}],
        [{"account_id": "account", "model": ""}],
        [choice | {"other": "field"}],
        [choice | {"effort": "extreme"}],
        [None],
        ["model"],
        {"account_id": "account"},
    ]
    for choices in invalid:
        with pytest.raises((IntegrityError, DataError)), db.begin_nested():
            db.execute(
                insert(t.assignment).values(
                    scope="role", item="reviewer", level="", choices=choices, revision=1, changed_by="owner"
                )
            )
    for changes in ({"revision": 0}, {"scope": "unknown"}, {"level": "cheap"}):
        with pytest.raises(IntegrityError), db.begin_nested():
            db.execute(
                insert(t.assignment).values(
                    **(
                        dict(
                            scope="role",
                            item="reviewer",
                            level="",
                            choices=[choice],
                            revision=1,
                            changed_by="owner",
                        )
                        | changes
                    )
                )
            )
    db.execute(
        insert(t.assignment).values(
            scope="work", item="reserved", level="", choices=[choice] * 20, revision=1, changed_by="owner"
        )
    )


def test_assignment_effort_migration_round_trip(engine):
    from alembic import command
    from sqlalchemy import text

    from aegisflow.db.migrate import alembic_config

    with engine.begin() as conn:
        command.downgrade(alembic_config(conn), "0044_code_map_settings")
        conn.execute(text("DELETE FROM assignment WHERE scope = 'role' AND item = 'effort-roundtrip'"))
        legacy = '[{"account_id":"old","model":"old-model"}]'
        conn.execute(
            text(
                "INSERT INTO assignment (scope,item,level,choices,revision,changed_by) "
                "VALUES ('role','effort-roundtrip','', CAST(:choices AS jsonb),1,'test')"
            ),
            {"choices": legacy},
        )
        command.upgrade(alembic_config(conn), "head")
        with_effort = '[{"account_id":"old","model":"old-model","effort":"medium"}]'
        conn.execute(
            text("UPDATE assignment SET choices = CAST(:choices AS jsonb) WHERE item='effort-roundtrip'"),
            {"choices": with_effort},
        )
        conn.execute(
            text(
                "INSERT INTO assignment (scope,item,level,choices,revision,changed_by) "
                "VALUES ('role','effort-legacy','', CAST(:choices AS jsonb),1,'test')"
            ),
            {"choices": legacy},
        )
        command.downgrade(alembic_config(conn), "0044_code_map_settings")
        rows = (
            conn.execute(text("SELECT choices FROM assignment WHERE item LIKE 'effort-%' ORDER BY item"))
            .scalars()
            .all()
        )
        assert rows == [
            [{"account_id": "old", "model": "old-model"}],
            [{"account_id": "old", "model": "old-model"}],
        ]
        command.upgrade(alembic_config(conn), "head")
