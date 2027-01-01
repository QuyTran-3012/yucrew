import hashlib
import socket
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from psycopg import DatabaseError
from sqlalchemy import Connection, Engine, func, insert, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError, OperationalError

from aegisflow.db import tables
from aegisflow.db.engine import etag_of, make_engine
from aegisflow.db.migrate import alembic_config, migrate, schema_report

# Lấy bản mới nhất từ thư mục migration để thêm migration không làm hỏng các ca này.
HEAD_REVISION = ScriptDirectory(
    str(Path(__file__).resolve().parents[2] / "aegisflow/db/migrations")
).get_current_head()

SHA = "a" * 64


@pytest.fixture
def scratch(engine: Engine, database_url: str) -> Iterator[Callable[[], Engine]]:
    """Database rỗng tạm thời; tên luôn bắt đầu bằng aegisflow_test."""
    admin = engine.execution_options(isolation_level="AUTOCOMMIT")
    created: list[Engine] = []

    def make() -> Engine:
        name = f"aegisflow_test_{uuid.uuid4().hex}"
        with admin.connect() as connection:
            connection.execute(text(f"CREATE DATABASE {name}"))
        url = make_url(database_url).set(database=name).render_as_string(hide_password=False)
        created.append(make_engine(url))
        return created[-1]

    yield make
    for other in created:
        other.dispose()
        with admin.connect() as connection:
            connection.execute(text(f"DROP DATABASE {other.url.database} WITH (FORCE)"))


def _add(connection: Connection, table, **values) -> None:
    connection.execute(insert(table).values(**values))


def _stage_run(connection: Connection, project_id: str, request_id: str, run_id: str, **over) -> None:
    values = {
        "project_id": project_id,
        "request_id": request_id,
        "id": run_id,
        "stage_id": "some_stage",
        "scope": "request",
        "revision": 1,
        "status": "running",
    }
    _add(connection, tables.stage_run, **values | over)


def _task(connection: Connection, project_id: str, request_id: str, task_id: str, key: str) -> None:
    _add(
        connection,
        tables.task,
        project_id=project_id,
        request_id=request_id,
        id=task_id,
        key=key,
        title="Task",
        status="planned",
        revision=1,
        token_estimate=10,
    )


def _attempt(connection: Connection, project_id: str, run_id: str, attempt_id: str) -> None:
    _add(
        connection,
        tables.attempt,
        project_id=project_id,
        stage_run_id=run_id,
        request_id=connection.scalar(
            select(tables.stage_run.c.request_id).where(
                tables.stage_run.c.project_id == project_id, tables.stage_run.c.id == run_id
            )
        ),
        id=attempt_id,
        generation=0,
        policy_epoch=0,
    )


def _gate(connection: Connection, project_id: str, request_id: str, run_id: str, kind: str = "plan") -> None:
    _add(
        connection,
        tables.gate,
        project_id=project_id,
        request_id=request_id,
        gate_run_id=run_id,
        kind=kind,
        target_revision=1,
        revision=1,
        digest=SHA,
    )


def _rejected_by(connection: Connection, table, **values) -> str:
    """Tên ràng buộc đã từ chối hàng; giao dịch ngoài vẫn dùng tiếp được."""
    with pytest.raises(IntegrityError) as error:
        with connection.begin_nested():
            _add(connection, table, **values)
    orig = error.value.orig
    assert isinstance(orig, DatabaseError)
    return str(orig.diag.constraint_name)


def _binding(project_id: str) -> dict:
    return {
        "project_id": project_id,
        "url": "https://github.com/owner/repo",
        "identity": "owner/repo",
        "default_branch": "main",
        "profile_ref": "default",
        "permissions": {},
        "permission_revision": 1,
        "epoch": 0,
        "revision": 1,
        "status": "registered",
    }


def _artifact(project_id: str, request_id: str, run_id: str, attempt_id: str, **over) -> dict:
    return {
        "project_id": project_id,
        "id": uuid.uuid4().hex,
        "request_id": request_id,
        "stage_run_id": run_id,
        "attempt_id": attempt_id,
        "kind": "diff",
        "schema_version": 1,
        "scope": "request",
        "base_sha": "b" * 40,
        "snapshot_id": "snapshot",
        "sha256": SHA,
        "blob_sha256": SHA,
        "size_bytes": 1,
        "media_type": "text/plain",
        "producer": "worker",
    } | over


def test_cross_project_artifact_is_rejected(db, make_project, make_request):
    ids = {}
    for name in ("a", "b"):
        project = make_project(name)
        request = make_request(project)
        _task(db, project, request, f"task-{name}", "TASK-1")
        _stage_run(db, project, request, f"run-{name}")
        _attempt(db, project, f"run-{name}", f"attempt-{name}")
        ids[name] = (project, request, f"run-{name}", f"attempt-{name}")
    project, request, run, attempt = ids["a"]
    _, _, other_run, other_attempt = ids["b"]
    second_request = make_request(project)
    _stage_run(db, project, second_request, "run-second")
    _attempt(db, project, "run-second", "attempt-second")
    _task(db, project, second_request, "task-second", "TASK-2")
    _add(db, tables.artifact, **_artifact(*ids["a"]))

    def rejected_by(**wrong) -> str:
        return _rejected_by(db, tables.artifact, **_artifact(project, request, run, attempt) | wrong)

    stage_run_fk = "fk_artifact_project_id_request_id_stage_run_id"
    attempt_fk = "fk_artifact_project_id_stage_run_id_attempt_id"
    task_fk = "fk_artifact_project_id_request_id_task_id"
    # Run của B: khóa attempt cũng buộc phải vỡ, vì không attempt nào của A thuộc run đó.
    assert rejected_by(stage_run_id=other_run, attempt_id=other_attempt) in {stage_run_fk, attempt_fk}
    # Chỉ khóa stage_run chặn được: run của request khác, kèm đúng attempt của run đó.
    assert rejected_by(stage_run_id="run-second", attempt_id="attempt-second") == stage_run_fk
    assert rejected_by(attempt_id=other_attempt) == attempt_fk
    assert rejected_by(attempt_id="attempt-second") == attempt_fk
    assert rejected_by(scope="task", task_id="task-b") == task_fk
    assert rejected_by(scope="task", task_id="task-second") == task_fk


def test_scope_and_task_id_must_agree(db, make_project, make_request):
    project = make_project("a")
    request = make_request(project)
    with pytest.raises(IntegrityError, match="ck_stage_run_scope_task"):
        _stage_run(db, project, request, "run", scope="task")


def test_status_outside_the_contract_enum_is_rejected(make_project, make_request):
    with pytest.raises(IntegrityError, match="ck_request_status"):
        make_request(make_project("a"), status="done")


def test_same_task_key_is_allowed_in_two_projects(db, make_project, make_request):
    for name in ("a", "b"):
        project = make_project(name)
        _task(db, project, make_request(project), f"task-{name}", "TASK-1")
    assert db.scalars(select(tables.task.c.key)).all() == ["TASK-1", "TASK-1"]
    row = db.execute(select(tables.task.c.project_id, tables.task.c.request_id)).first()
    assert row is not None
    with pytest.raises(IntegrityError, match="uq_task_project_id_request_id_key"):
        _task(db, row.project_id, row.request_id, "task-c", "TASK-1")


def test_gate_accepts_only_one_approval(db, make_project, make_request):
    project = make_project("a")
    request = make_request(project)
    _stage_run(db, project, request, "run", status="waiting_approval")
    _add(db, tables.actor, id="owner", kind="owner", name="Owner")
    _gate(db, project, request, "run")
    approval = {
        "project_id": project,
        "request_id": request,
        "gate_run_id": "run",
        "gate": "plan",
        "target_id": "plan",
        "revision": 1,
        "digest": SHA,
        "decision": "approved",
        "actor_id": "owner",
    }
    _add(db, tables.approval, id="first", **approval)
    with pytest.raises(IntegrityError, match="uq_approval_project_id_gate_run_id"):
        _add(db, tables.approval, id="second", **approval)


def test_approval_needs_a_gate_of_the_same_kind(db, make_project, make_request):
    project = make_project("a")
    request = make_request(project)
    _stage_run(db, project, request, "run", status="waiting_approval")
    _add(db, tables.actor, id="owner", kind="owner", name="Owner")
    approval = {
        "project_id": project,
        "id": "decision",
        "request_id": request,
        "gate_run_id": "run",
        "gate": "plan",
        "target_id": "plan",
        "revision": 1,
        "digest": SHA,
        "decision": "approved",
        "actor_id": "owner",
    }
    gate_fk = "fk_approval_project_id_gate_run_id_gate"
    assert _rejected_by(db, tables.approval, **approval) == gate_fk
    _gate(db, project, request, "run", kind="design")
    assert _rejected_by(db, tables.approval, **approval) == gate_fk
    _add(db, tables.approval, **approval | {"gate": "design"})


def test_usage_identity_includes_the_provider(db, make_project, make_request):
    project = make_project("a")
    request = make_request(project)
    _stage_run(db, project, request, "run")
    _attempt(db, project, "run", "attempt")

    def usage(usage_id: str, provider: str) -> dict:
        return {
            "project_id": project,
            "id": usage_id,
            "attempt_id": "attempt",
            "provider": provider,
            "source_namespace": "namespace",
            "provider_call_id": "call",
            "payload": {},
        }

    _add(db, tables.usage_record, **usage("first", "one"))
    _add(db, tables.usage_record, **usage("second", "two"))
    assert (
        _rejected_by(db, tables.usage_record, **usage("third", "one"))
        == "uq_usage_record_provider_source_namespace_provider_call_id"
    )
    seq = tables.usage_record.c.seq
    assert db.scalars(select(tables.usage_record.c.id).order_by(seq)).all() == ["first", "second"]


def test_carryovers_keep_their_insertion_order(db, make_project, make_request):
    project = make_project("a")
    request = make_request(project)
    _stage_run(db, project, request, "run")
    _gate(db, project, request, "run")
    _add(db, tables.actor, id="owner", kind="owner", name="Owner")
    _add(
        db,
        tables.approval,
        project_id=project,
        id="decision",
        request_id=request,
        gate_run_id="run",
        gate="plan",
        target_id="plan",
        revision=1,
        digest=SHA,
        decision="approved",
        actor_id="owner",
    )
    for carryover_id in ("z", "a"):
        _add(
            db,
            tables.approval_carryover,
            project_id=project,
            id=carryover_id,
            approval_id="decision",
            payload={},
        )
    carryover = tables.approval_carryover.c
    assert db.scalars(select(carryover.id).order_by(carryover.seq)).all() == ["z", "a"]


def test_plan_artifact_must_exist_in_the_project(db, make_project, make_request):
    projects = {}
    for name in ("a", "b"):
        project = make_project(name)
        request = make_request(project)
        _stage_run(db, project, request, f"run-{name}")
        _attempt(db, project, f"run-{name}", f"attempt-{name}")
        artifact = _artifact(project, request, f"run-{name}", f"attempt-{name}", id=f"artifact-{name}")
        _add(db, tables.artifact, **artifact)
        projects[name] = (project, request)
    project, request = projects["a"]
    plan = {"project_id": project, "request_id": request, "digest": SHA, "payload": {}}
    assert (
        _rejected_by(db, tables.plan, **plan, version=1, artifact_id="artifact-b")
        == "fk_plan_project_id_request_id_artifact_id"
    )
    _add(db, tables.plan, **plan, version=1, artifact_id="artifact-a")


def test_attempt_checkpoint_must_exist_in_the_project(db, make_project, make_request):
    projects = {}
    for name in ("a", "b"):
        project = make_project(name)
        request = make_request(project)
        _stage_run(db, project, request, f"run-{name}")
        _add(
            db,
            tables.system_record,
            project_id=project,
            id=f"record-{name}",
            request_id=request,
            kind="checkpoint",
            producer="worker",
            payload={},
        )
        projects[name] = (project, request)
    attempt = {
        "project_id": projects["a"][0],
        "request_id": projects["a"][1],
        "stage_run_id": "run-a",
        "generation": 0,
        "policy_epoch": 0,
    }
    assert (
        _rejected_by(db, tables.attempt, **attempt, id="wrong", checkpoint_id="record-b")
        == "fk_attempt_project_id_checkpoint_id"
    )
    _add(db, tables.attempt, **attempt, id="right", checkpoint_id="record-a")


def test_binding_profile_must_exist_in_the_project(db, make_project):
    first, second = make_project("a"), make_project("b")
    _add(db, tables.repository_profile, project_id=second, ref="default")
    assert (
        _rejected_by(db, tables.repository_binding, **_binding(first), id="repo")
        == "fk_repository_binding_project_id_profile_ref"
    )


def test_one_running_operation_per_repository(db, make_project):
    project = make_project("a")
    _add(db, tables.repository_profile, project_id=project, ref="default")
    binding = _binding(project)
    _add(db, tables.repository_binding, id="repo", **binding)
    with pytest.raises(IntegrityError, match="uq_repository_binding_"):
        with db.begin_nested():
            _add(db, tables.repository_binding, id="again", **binding)

    def operation(operation_id: str, status: str) -> None:
        _add(
            db,
            tables.repository_operation,
            project_id=project,
            id=operation_id,
            repository_id="repo",
            action="sync",
            status=status,
            epoch=0,
        )

    operation("done", "succeeded")
    operation("first", "running")
    with pytest.raises(IntegrityError, match="uq_repository_operation_running"):
        operation("second", "running")


def test_empty_and_populated_databases_reach_the_same_constraints(scratch):
    empty, populated = scratch(), scratch()
    with empty.connect() as connection:
        fresh = migrate(connection, "head")
    with populated.connect() as connection:
        migrate(connection, "head")
    with populated.begin() as connection:
        _add(connection, tables.project, id="p", name="p")
        _add(
            connection,
            tables.request,
            project_id="p",
            id="r",
            key="REQ-001",
            title="t",
            workflow="feature",
            status="planning",
        )
        _task(connection, "p", "r", "t", "TASK-1")
        _stage_run(connection, "p", "r", "run")
        _gate(connection, "p", "r", "run")
    with populated.connect() as connection:
        upgraded = migrate(connection, "head")
    assert upgraded == fresh
    assert fresh.revision == HEAD_REVISION
    assert set(fresh.tables) == set(tables.metadata.tables)
    assert any("uq_repository_operation_running" in item for item in fresh.constraints)


def test_downgrade_then_upgrade_round_trips(scratch):
    other = scratch()
    with other.connect() as connection:
        first = migrate(connection)
    with other.begin() as connection:
        command.downgrade(alembic_config(connection), "base")
    with other.connect() as connection:
        assert schema_report(connection).tables == ()
    with other.connect() as connection:
        assert migrate(connection) == first


def test_code_graph_migration_round_trip_in_test_database(engine):
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            command.downgrade(alembic_config(connection), "0042_password_login")
            assert "code_graph" not in schema_report(connection).tables
            command.upgrade(alembic_config(connection), "head")
            assert "code_graph" in schema_report(connection).tables
            context = MigrationContext.configure(
                connection,
                opts={
                    "compare_type": True,
                    "compare_server_default": True,
                    "include_name": lambda name, type_, parent: (
                        type_ != "table" or not name.startswith("procrastinate_")
                    ),
                },
            )
            differences = compare_metadata(context, tables.metadata)
            assert differences == []
        finally:
            transaction.rollback()


def test_first_run_migration_round_trip(scratch):
    other = scratch()
    first_run = tables.safe_setting.c.key == "first_run"
    with other.begin() as conn:
        command.upgrade(alembic_config(conn), "0048_first_run")
        _add(conn, tables.actor, id="migration-owner", kind="owner", name="Owner")
        _add(
            conn,
            tables.safe_setting,
            key="first_run",
            value={"mode": "trial"},
            revision=1,
            changed_by="migration-owner",
        )
        command.downgrade(alembic_config(conn), "0047_bootstrap_token")
        assert conn.scalar(select(func.count()).select_from(tables.safe_setting).where(first_run)) == 0
        command.upgrade(alembic_config(conn), "0048_first_run")


def test_no_change_downgrade_maps_only_new_value(scratch):
    other = scratch()
    with other.begin() as conn:
        migrate(conn)
        _add(conn, tables.project, id="p", name="p")
        _add(
            conn,
            tables.request,
            project_id="p",
            id="r",
            key="REQ-001",
            title="t",
            workflow="feature",
            status="planning",
        )
        _stage_run(conn, "p", "r", "run")
        _attempt(conn, "p", "run", "attempt")
        conn.execute(tables.attempt.update().values(error_kind="no_change"))
        command.downgrade(alembic_config(conn), "0032_drop_account_models")
        assert conn.scalar(select(tables.attempt.c.error_kind)) == "stale_revision"


def test_every_foreign_key_has_a_covering_index(engine):
    # Index từng phần không đủ: kiểm tra khóa ngoại phải thấy mọi hàng.
    query = text(
        """
        SELECT c.conrelid::regclass::text AS table_name, c.conname
        FROM pg_constraint c
        WHERE c.contype = 'f' AND c.conrelid::regclass::text NOT LIKE 'procrastinate%' AND NOT EXISTS (
            SELECT 1 FROM pg_index i
            WHERE i.indrelid = c.conrelid AND i.indpred IS NULL
              AND (i.indkey::int2[])[0:cardinality(c.conkey) - 1] @> c.conkey
        )
        """
    )
    with engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM pg_constraint WHERE contype = 'f'")).scalar()
        assert connection.execute(query).all() == []


def test_models_match_migration(engine, scratch):
    with engine.connect() as connection:
        context = MigrationContext.configure(
            connection,
            opts={
                "compare_type": True,
                "compare_server_default": True,
                "include_name": lambda name, type_, parent: (
                    type_ != "table" or not name.startswith("procrastinate_")
                ),
            },
        )
        assert compare_metadata(context, tables.metadata) == []
        migrated = schema_report(connection)
    # compare_metadata bỏ qua CHECK, nên so thêm với schema dựng thẳng từ model.
    modelled = scratch()
    with modelled.begin() as connection:
        tables.metadata.create_all(connection)
        assert schema_report(connection).constraints == migrated.constraints


def test_failure_message_says_not_reachable_only_without_a_server(describe_failure):
    password = uuid.uuid4().hex
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))  # giữ cổng nhưng không listen
        url = f"postgresql+psycopg://u:{password}@127.0.0.1:{closed.getsockname()[1]}/aegisflow_test"
        message = describe_failure(url, RuntimeError(f"refused {password}"))
    assert "not reachable" in message and "scripts/test-db.sh up" in message
    assert "refused" in message and password not in message


def test_failure_message_keeps_server_errors(describe_failure, database_url):
    password = uuid.uuid4().hex
    url = make_url(database_url).set(username="no_such_role", password=password)
    broken = make_engine(url.render_as_string(hide_password=False))
    with pytest.raises(OperationalError) as error:
        broken.connect()
    message = describe_failure(url.render_as_string(hide_password=False), error.value)
    assert 'role "no_such_role" does not exist' in message
    assert "not reachable" not in message and password not in message


def test_etag_of():
    assert etag_of("request-1", 3) == f'"{hashlib.sha256(b"request-1").hexdigest()[:24]}:3"'


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+psycopg://u@127.0.0.1:5436/aegisflow",
        "postgresql+psycopg://u@127.0.0.1:5436/aegisflow_test_other",
        "postgresql+psycopg://u@127.0.0.1:5436/aegisflow_test?dbname=aegisflow",
        "postgresql+psycopg://u@127.0.0.1:5436",
    ],
)
def test_conftest_refuses_other_database_names(require_test_url, url):
    with pytest.raises(ValueError, match="aegisflow_test"):
        require_test_url(url)


def test_baseline_migration_roundtrip_preserves_0007_data(engine, db, make_project, make_request):
    project = make_project("migration-baseline")
    request = make_request(project)
    with engine.begin() as conn:
        command.downgrade(alembic_config(conn), "0007_merge")
        assert conn.scalar(select(tables.request.c.id).where(tables.request.c.id == request)) == request
        migrate(conn)
        assert conn.scalar(select(func.count()).select_from(tables.ui_baseline)) == 0
        command.downgrade(alembic_config(conn), "0007_merge")
        migrate(conn)
        assert conn.scalar(select(tables.request.c.id).where(tables.request.c.id == request)) == request
        assert conn.scalar(text("SELECT version_num FROM alembic_version")) == HEAD_REVISION


def test_design_thread_migration_roundtrip_preserves_0008_data(engine, db, make_project, make_request):
    project = make_project("migration-design-thread")
    request = make_request(project)
    with engine.begin() as conn:
        command.downgrade(alembic_config(conn), "0008_ui_baseline")
        assert conn.scalar(select(tables.request.c.id).where(tables.request.c.id == request)) == request
        migrate(conn)
        assert conn.scalar(select(func.count()).select_from(tables.design_thread)) == 0
        command.downgrade(alembic_config(conn), "0008_ui_baseline")
        migrate(conn)
        assert conn.scalar(select(tables.request.c.id).where(tables.request.c.id == request)) == request
        assert conn.scalar(text("SELECT version_num FROM alembic_version")) == HEAD_REVISION


def test_base_refresh_migration_backfills_success_and_rejects_raw_errors(scratch):
    from datetime import UTC, datetime, timedelta

    other = scratch()
    at = datetime(2026, 12, 29, tzinfo=UTC)
    with other.begin() as conn:
        migrate(conn, "0026_drop_setup_token")
        conn.execute(text("INSERT INTO project(id,name) VALUES ('p','p')"))
        conn.execute(text("INSERT INTO repository_profile(project_id,ref) VALUES ('p','default')"))
        conn.execute(
            text("""INSERT INTO repository_binding
            (project_id,id,url,identity,default_branch,profile_ref,permissions,permission_revision,epoch,revision,status)
            VALUES ('p','repo','https://github.com/owner/repo','owner/repo','main','default','{}',1,0,1,'ready')""")
        )
        for id_, action, status, finished in (
            ("clone", "clone", "succeeded", at - timedelta(minutes=2)),
            ("sync", "sync", "succeeded", at - timedelta(minutes=1)),
            ("failed", "sync", "failed", at),
            ("check", "check-access", "succeeded", at),
        ):
            conn.execute(
                text("""INSERT INTO repository_operation
                (project_id,id,repository_id,action,status,epoch,finished_at)
                VALUES ('p',:id,'repo',:action,:status,0,:finished)"""),
                {"id": id_, "action": action, "status": status, "finished": finished},
            )
        migrate(conn)
        row = conn.execute(select(tables.repository_binding)).one()
        assert row.remote_fetched_at == at - timedelta(minutes=1)
        assert row.refreshed_at is None and row.refresh_error is None
        conn.execute(
            text(
                "INSERT INTO request(project_id,id,key,title,workflow,status) "
                "VALUES ('p','r','REQ-1','r','feature','planning')"
            )
        )
        for table, column in (("repository_binding", "refresh_error"), ("request", "base_refresh_error")):
            with pytest.raises(IntegrityError), conn.begin_nested():
                conn.execute(text(f"UPDATE {table} SET {column} = :value"), {"value": "raw response"})
            conn.execute(text(f"UPDATE {table} SET {column} = 'network_failed'"))


def test_github_token_draft_schema(engine):
    with engine.connect() as connection:
        columns = {
            row[0]
            for row in connection.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'github_token_draft'"
                )
            )
        }
    assert {
        "id",
        "project_id",
        "profile_ref",
        "can_read",
        "can_push",
        "can_open_pr",
        "ciphertext",
        "key_id",
        "worker_id",
        "lease_expires_at",
        "state",
        "result_code",
        "expires_at",
        "revision",
    } <= columns
