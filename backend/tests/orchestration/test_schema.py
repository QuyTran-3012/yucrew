import hashlib
from importlib import metadata, resources
from pathlib import Path

import pytest
from psycopg import DatabaseError
from sqlalchemy import insert, inspect
from sqlalchemy.exc import IntegrityError

from aegisflow.db import tables


def test_orchestration_schema_has_durable_worker_tables(engine):
    with engine.connect() as connection:
        names = set(inspect(connection).get_table_names())
    assert {"retry_grant", "recovery_step", "external_operation", "worker_heartbeat", "incident"} <= names


def test_procrastinate_schema_matches_the_pinned_version():
    assert metadata.version("procrastinate") == "3.12.0"
    installed = resources.files("procrastinate").joinpath("sql/schema.sql").read_bytes()
    copied = (Path(tables.__file__).parent / "migrations/procrastinate_3_12_0.sql").read_bytes()
    assert hashlib.sha256(installed).digest() == hashlib.sha256(copied).digest()


def test_skipped_run_needs_a_reason(db, make_project, make_request):
    project = make_project("project")
    request = make_request(project)
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(
                insert(tables.stage_run).values(
                    project_id=project,
                    request_id=request,
                    id="run",
                    stage_id="stage",
                    scope="request",
                    revision=1,
                    status="skipped",
                )
            )


def test_upgrade_from_k03_keeps_rows(scratch):
    from sqlalchemy import text

    from aegisflow.db.migrate import migrate

    engine = scratch()
    with engine.begin() as conn:
        migrate(conn, "0001_core")
        conn.execute(text("INSERT INTO project (id, name) VALUES ('p', 'P')"))
        conn.execute(
            text(
                "INSERT INTO request (project_id, id, key, title, workflow, status"
                ") VALUES ('p', 'r', 'R', 'R', 'feature', 'planning')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO stage_run (project_id, id, request_id, stage_id, scop"
                "e, revision, status) VALUES ('p', 's', 'r', 's', 'request', 1, 'r"
                "unning')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO attempt (project_id, id, stage_run_id, generation, po"
                "licy_epoch) VALUES ('p', 'a', 's', 1, 0)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO stage_run (project_id, id, request_id, stage_id, scop"
                "e, revision, status) VALUES ('p', 'skipped', 'r', 's', 'request',"
                " 1, 'skipped')"
            )
        )
        migrate(conn)
        assert conn.scalar(text("SELECT reason FROM stage_run WHERE id = 'skipped'")) == "legacy"
        assert conn.scalar(text("SELECT request_id FROM attempt WHERE id = 'a'")) == "r"
        assert conn.scalar(text("SELECT count(*) FROM stage_run WHERE id = 's'")) == 1
        assert conn.scalar(text("SELECT count(*) FROM request WHERE id = 'r'")) == 1


def test_environment_kind_survives_upgrade_and_blocks_downgrade(scratch):
    from alembic import command
    from sqlalchemy import text

    from aegisflow.db.migrate import alembic_config, migrate

    engine = scratch()
    with engine.begin() as conn:
        migrate(conn, "0005_context")
        conn.execute(text("INSERT INTO project (id, name) VALUES ('p', 'P')"))
        conn.execute(
            text(
                "INSERT INTO request (project_id, id, key, title, workflow, status) "
                "VALUES ('p', 'r', 'R', 'R', 'feature', 'planning')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO stage_run (project_id, id, request_id, stage_id, scope, revision, status) "
                "VALUES ('p', 's', 'r', 's', 'request', 1, 'running')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO attempt (project_id, id, stage_run_id, request_id, generation, policy_epoch) "
                "VALUES ('p', 'missing', 's', 'r', 1, 0)"
            )
        )
        conn.execute(text("UPDATE attempt SET error_kind = 'crash' WHERE id = 'missing'"))

    with engine.begin() as conn:
        migrate(conn, "head")
        assert conn.scalar(text("SELECT error_kind FROM attempt WHERE id = 'missing'")) == "crash"
        conn.execute(text("UPDATE attempt SET error_kind = 'environment_missing' WHERE id = 'missing'"))
        with pytest.raises(RuntimeError, match="environment_missing"):
            command.downgrade(alembic_config(conn), "0005_context")


def test_two_writers_for_one_request_are_rejected(engine, db, make_project, make_request):
    from concurrent.futures import ThreadPoolExecutor
    from datetime import UTC, datetime, timedelta
    from threading import Barrier

    project = make_project("project")
    request = make_request(project)
    with engine.begin() as conn:
        for run in ("one", "two"):
            conn.execute(
                insert(tables.stage_run).values(
                    project_id=project,
                    request_id=request,
                    id=run,
                    stage_id="stage",
                    scope="request",
                    revision=1,
                    status="running",
                )
            )
    barrier = Barrier(2, timeout=5)

    def write(run):
        try:
            with engine.begin() as conn:
                barrier.wait()
                conn.execute(
                    insert(tables.attempt).values(
                        project_id=project,
                        request_id=request,
                        stage_run_id=run,
                        id=run,
                        generation=1,
                        policy_epoch=0,
                        holds_write=True,
                        lease_expires_at=datetime.now(UTC) + timedelta(minutes=1),
                    )
                )
            return "won"
        except IntegrityError as error:
            assert getattr(error.orig, "sqlstate", None) == "23505"
            assert isinstance(error.orig, DatabaseError)
            assert error.orig.diag.constraint_name == "uq_attempt_writer"
            return "rejected"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(write, ("one", "two")))
    assert sorted(results) == ["rejected", "won"]


def test_plan_cannot_use_an_artifact_of_another_request(db, make_project, make_request):
    from tests.api.test_schema import _artifact, _attempt, _stage_run

    project = make_project("project")
    first = make_request(project)
    second = make_request(project)
    _stage_run(db, project, first, "run")
    _attempt(db, project, "run", "attempt")
    db.execute(insert(tables.artifact).values(**_artifact(project, first, "run", "attempt", id="artifact")))
    with pytest.raises(IntegrityError) as error:
        with db.begin_nested():
            db.execute(
                insert(tables.plan).values(
                    project_id=project,
                    request_id=second,
                    version=1,
                    digest="digest",
                    payload={},
                    artifact_id="artifact",
                )
            )
    assert isinstance(error.value.orig, DatabaseError)
    assert error.value.orig.diag.constraint_name == "fk_plan_project_id_request_id_artifact_id"


def test_upgrade_rejects_cross_request_plan_with_count_only(scratch):
    from sqlalchemy import text

    from aegisflow.db.migrate import migrate

    engine = scratch()
    with engine.begin() as conn:
        migrate(conn, "0001_core")
        conn.execute(text("INSERT INTO project (id, name) VALUES ('p', 'P')"))
        conn.execute(
            text(
                "INSERT INTO request (project_id, id, key, title, workflow, status"
                ") VALUES ('p', 'r1', 'R1', 'R', 'feature', 'planning'), ('p', 'r2"
                "', 'R2', 'R', 'feature', 'planning')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO stage_run (project_id, id, request_id, stage_id, scop"
                "e, revision, status) VALUES ('p', 's', 'r1', 's', 'request', 1, '"
                "running')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO attempt (project_id, id, stage_run_id, generation, po"
                "licy_epoch) VALUES ('p', 'a', 's', 1, 0)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO artifact (project_id, id, request_id, stage_run_id, a"
                "ttempt_id, kind, schema_version, scope, base_sha, snapshot_id, sh"
                "a256, blob_sha256, size_bytes, media_type, producer) VALUES ('p',"
                " 'artifact', 'r1', 's', 'a', 'diff', 1, 'request', 'base', 'snap'"
                ", 'hash', 'hash', 1, 'text/plain', 'worker')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO plan (project_id, request_id, version, digest, payloa"
                "d, artifact_id) VALUES ('p', 'r2', 1, 'digest', '{}', 'artifact')"
            )
        )
    with engine.begin() as conn:
        with pytest.raises(RuntimeError, match=r"^Plan references artifacts of other requests: 1$"):
            migrate(conn)


def test_migration_uses_current_schema_and_caller_transaction(scratch):
    from sqlalchemy import text

    from aegisflow.db.migrate import migrate

    engine = scratch()
    with engine.begin() as conn:
        conn.execute(text("CREATE SCHEMA isolated"))
    with engine.connect() as conn:
        transaction = conn.begin()
        conn.execute(text("SET LOCAL search_path TO isolated, public"))
        assert conn.scalar(text("SELECT current_schema()")) == "isolated"
        migrate(conn)
        assert conn.scalar(text("SELECT to_regclass('isolated.procrastinate_jobs')")) is not None
        transaction.rollback()
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT to_regclass('isolated.procrastinate_jobs')")) is None
        assert conn.scalar(text("SELECT to_regclass('isolated.request')")) is None


def test_db_fixture_clears_procrastinate_rows(engine, request):
    from sqlalchemy import text

    with engine.begin() as conn:
        conn.execute(text("INSERT INTO procrastinate_workers DEFAULT VALUES"))
        assert conn.scalar(text("SELECT count(*) FROM procrastinate_workers")) > 0
    conn = request.getfixturevalue("db")
    assert conn.scalar(text("SELECT count(*) FROM procrastinate_workers")) == 0


def test_reset_clears_procrastinate_rows(engine, db, tmp_path):
    from sqlalchemy import text

    from aegisflow.testing.faults import reset

    with engine.begin() as conn:
        conn.execute(text("INSERT INTO procrastinate_workers DEFAULT VALUES"))
        assert conn.scalar(text("SELECT count(*) FROM procrastinate_workers")) > 0
    reset(engine, tmp_path)
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM procrastinate_workers")) == 0


def test_task_key_is_unique_within_a_request_only(db, make_project, make_request):
    project = make_project("project")
    first, second = make_request(project), make_request(project)
    values = dict(project_id=project, key="TASK-1", title="T", status="planned", revision=1, token_estimate=1)
    db.execute(insert(tables.task).values(id="a", request_id=first, **values))
    db.execute(insert(tables.task).values(id="b", request_id=second, **values))
    with pytest.raises(IntegrityError), db.begin_nested():
        db.execute(insert(tables.task).values(id="c", request_id=first, **values))


def test_system_design_migration_preserves_old_request(scratch):
    from alembic import command
    from sqlalchemy import text

    from aegisflow.db.migrate import alembic_config, migrate

    engine = scratch()
    with engine.begin() as conn:
        migrate(conn, "0044_code_map_settings")
        conn.execute(text("INSERT INTO project (id, name) VALUES ('p', 'P')"))
        conn.execute(
            text(
                "INSERT INTO request (project_id, id, key, title, workflow, status, cursor) "
                "VALUES ('p', 'r', 'R', 'R', 'feature', 'planning', 1)"
            )
        )
        migrate(conn)
        row = conn.execute(
            text("SELECT design_choice, design_scope, intake_facts, cursor FROM request WHERE id = 'r'")
        ).one()
        assert tuple(row) == (None, None, None, 1)
        command.downgrade(alembic_config(conn), "0044_code_map_settings")
        assert conn.scalar(text("SELECT cursor FROM request WHERE id = 'r'")) == 1
        migrate(conn)
        assert conn.scalar(text("SELECT design_choice FROM request WHERE id = 'r'")) is None
