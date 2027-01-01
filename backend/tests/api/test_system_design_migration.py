"""Nâng cấp giữ nguyên yêu cầu và vị trí stage theo schema cũ."""

from uuid import uuid4

from alembic import command
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from aegisflow.db.migrate import alembic_config, migrate


def test_0045_round_trip_preserves_old_request_stage_positions(engine):
    with engine.begin() as conn:
        leftovers = conn.execute(
            text("SELECT nspname FROM pg_namespace WHERE left(nspname, 14) = 'system_design_'")
        ).scalars()
        for leftover in leftovers:
            conn.execute(text(f'DROP SCHEMA "{leftover}" CASCADE'))
    schema = "system_design_" + uuid4().hex
    try:
        with engine.connect() as conn, conn.begin():
            conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            migrate(conn, "0044_code_map_settings")
            conn.execute(text("INSERT INTO project (id,name) VALUES ('p','Old schema')"))
            old_stages = ("context_pack", "intake", "plan", "gate_plan")
            for index, cursor in enumerate(range(len(old_stages) + 1)):
                request_id = f"old-{index}"
                conn.execute(
                    text(
                        "INSERT INTO request (project_id,id,key,title,workflow,status,cursor) "
                        "VALUES ('p',:id,:key,'Old request','feature','running',:cursor)"
                    ),
                    {"id": request_id, "key": f"REQ-{index}", "cursor": cursor},
                )
                for step_index, stage_id in enumerate(old_stages):
                    conn.execute(
                        text(
                            "INSERT INTO stage_run "
                            "(project_id,id,request_id,stage_id,scope,revision,status,step_index) "
                            "VALUES ('p',:id,:request,:stage,'request',1,'queued',:position)"
                        ),
                        {
                            "id": f"run-{index}-{step_index}",
                            "request": request_id,
                            "stage": stage_id,
                            "position": step_index,
                        },
                    )

            migrate(conn, "0045_system_design")
            rows = conn.execute(
                text(
                    "SELECT r.id,r.cursor,r.design_choice,array_agg(s.stage_id ORDER BY s.step_index),"
                    "array_agg(s.step_index ORDER BY s.step_index) "
                    "FROM request r JOIN stage_run s ON s.request_id=r.id "
                    "GROUP BY r.id,r.cursor,r.design_choice ORDER BY r.id"
                )
            ).all()
            assert rows == [
                (f"old-{index}", index, None, list(old_stages), [0, 1, 2, 3]) for index in range(5)
            ]

            command.downgrade(alembic_config(conn), "0044_code_map_settings")
            assert conn.scalar(text("SELECT count(*) FROM request WHERE id LIKE 'old-%'")) == 5
            migrate(conn, "0045_system_design")
            assert conn.scalar(text("SELECT count(*) FROM request WHERE design_choice IS NULL")) == 5
    finally:
        with engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))


def test_0045_downgrade_refuses_unfinished_design_request(engine):
    with engine.begin() as conn:
        leftovers = conn.execute(
            text("SELECT nspname FROM pg_namespace WHERE left(nspname, 14) = 'system_design_'")
        ).scalars()
        for leftover in leftovers:
            conn.execute(text(f'DROP SCHEMA "{leftover}" CASCADE'))
    schema = "system_design_" + uuid4().hex
    try:
        with engine.connect() as conn, conn.begin():
            conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            migrate(conn, "0044_code_map_settings")
            conn.execute(text("INSERT INTO project (id,name) VALUES ('p','Design')"))
            migrate(conn, "0045_system_design")
            conn.execute(
                text(
                    "INSERT INTO request (project_id,id,key,title,workflow,status,cursor,design_choice) "
                    "VALUES ('p','active','REQ-1','Active','feature','running',2,'auto')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO stage_run "
                    "(project_id,id,request_id,stage_id,scope,revision,status,step_index) "
                    "VALUES ('p','design-run','active','system_design','request',1,'succeeded',2)"
                )
            )
            # Requests created after the upgrade always have a choice, including
            # workflows whose pinned registry has no system_design stage.
            conn.execute(
                text(
                    "INSERT INTO request (project_id,id,key,title,workflow,status,cursor,design_choice) "
                    "VALUES ('p','small','REQ-3','Small','bugfix','running',1,'auto')"
                )
            )
            savepoint = conn.begin_nested()
            try:
                command.downgrade(alembic_config(conn), "0044_code_map_settings")
            except DBAPIError as error:
                assert "unfinished system design request" in str(error).lower()
                savepoint.rollback()
            else:
                savepoint.commit()
                raise AssertionError("downgrade removed fields for an unfinished design request")
            conn.execute(text("UPDATE request SET status='merged' WHERE id='active'"))
            conn.execute(
                text(
                    "INSERT INTO request (project_id,id,key,title,workflow,status,cursor,design_choice) "
                    "VALUES ('p','retryable','REQ-2','Retryable','feature','failed',2,'skip')"
                )
            )
            savepoint = conn.begin_nested()
            try:
                command.downgrade(alembic_config(conn), "0044_code_map_settings")
            except DBAPIError as error:
                assert "unfinished system design request" in str(error).lower()
                savepoint.rollback()
            else:
                savepoint.commit()
                raise AssertionError("downgrade removed choices from a retryable failed request")
            conn.execute(text("UPDATE request SET status='cancelled' WHERE id='retryable'"))
            command.downgrade(alembic_config(conn), "0044_code_map_settings")
    finally:
        with engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
