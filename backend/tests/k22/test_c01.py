"""Schema Library: dữ liệu cũ, ràng buộc, lịch sử và kế hoạch truy vấn thật."""

import json
from pathlib import Path
from typing import get_args

import pytest
from alembic import command
from psycopg import DatabaseError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from aegisflow.contracts.library import LibraryKind
from aegisflow.db.migrate import alembic_config, migrate, schema_report
from aegisflow.orchestration.registry import load_registry
from tests.api import conftest as api_fixtures

database_url = api_fixtures.database_url
engine = api_fixtures.engine

D = "a" * 64
E = "b" * 64


def sql(conn, query, **values):
    return conn.execute(text(query), values)


def constraint(error):
    assert isinstance(error.orig, DatabaseError)
    return error.orig.diag.constraint_name


def reject(conn, name, query, **values):
    with pytest.raises(IntegrityError) as error, conn.begin_nested():
        sql(conn, query, **values)
    assert constraint(error.value) == name


@pytest.fixture
def old(engine):
    with engine.connect() as conn, conn.begin():
        sql(conn, "CREATE SCHEMA library_upgrade")
        sql(conn, "SET LOCAL search_path TO library_upgrade")
        migrate(conn, "0019_ask_manager")
        sql(conn, "INSERT INTO actor (id,kind,name) VALUES ('owner','owner','Owner')")
        sql(conn, "INSERT INTO project (id,name) VALUES ('p','Demo'),('q','Other')")
        sql(conn, "INSERT INTO agent_snapshot VALUES (:d,:d,:d,'{}','{}','installed',now())", d=D)
        sql(
            conn,
            "INSERT INTO request (project_id,id,key,title,workflow,status,agent_version) "
            "VALUES ('p','r','REQ-1','Demo','feature','running',:d)",
            d=D,
        )
        stage = next(iter(load_registry(Path(__file__).resolve().parents[3]).stages))
        sql(
            conn,
            "INSERT INTO stage_run (project_id,id,request_id,stage_id,scope,revision,status) "
            "VALUES ('p','run','r',:stage,'request',1,'running')",
            stage=stage,
        )
        sql(
            conn,
            "INSERT INTO attempt (project_id,id,request_id,stage_run_id,generation,policy_epoch) "
            "VALUES ('p','attempt','r','run',0,0)",
        )
        yield conn
        conn.rollback()


def rows(conn, name):
    return sql(conn, f"SELECT to_jsonb(t) FROM {name} t ORDER BY 1").scalars().all()


def test_upgrade_roundtrip_preserves_rows_digests_and_heap(old):
    names = (
        "request",
        "agent_snapshot",
        "attempt",
        "evaluation_version",
        "context_manifest",
        "knowledge_use",
    )
    footprint_sql = """
      SELECT pg_get_functiondef(oid) FROM pg_proc WHERE pronamespace=current_schema()::regnamespace
      UNION ALL SELECT pg_get_triggerdef(t.oid) FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
      WHERE c.relnamespace=current_schema()::regnamespace AND NOT tgisinternal ORDER BY 1
    """
    footprint = sql(old, footprint_sql).all()
    before = {name: rows(old, name) for name in names}
    schema = schema_report(old)
    heap = sql(old, "SELECT relfilenode FROM pg_class WHERE oid='request'::regclass").scalar_one()
    migrate(old, "0020_stack_library")
    assert sql(old, "SELECT relfilenode FROM pg_class WHERE oid='request'::regclass").scalar_one() == heap
    assert sql(old, "SELECT library_binding FROM request").scalar_one() is None
    assert {name: rows(old, name) for name in names if name != "request"} == {
        name: before[name] for name in names if name != "request"
    }
    assert [
        {k: v for k, v in row.items() if k != "library_binding"} for row in rows(old, "request")
    ] == before["request"]
    column = sql(
        old,
        "SELECT column_default,attmissingval FROM information_schema.columns c "
        "JOIN pg_attribute a ON a.attrelid='request'::regclass AND a.attname=c.column_name "
        "WHERE c.table_schema=current_schema() AND c.table_name='request' "
        "AND c.column_name='library_binding'",
    ).one()
    assert column == (None, None)
    command.downgrade(alembic_config(old), "0019_ask_manager")
    assert schema_report(old) == schema
    assert sql(old, footprint_sql).all() == footprint
    assert {name: rows(old, name) for name in names} == before
    migrate(old, "0020_stack_library")
    assert [
        {k: v for k, v in row.items() if k != "library_binding"} for row in rows(old, "request")
    ] == before["request"]
    assert rows(old, "agent_snapshot") == before["agent_snapshot"]
    assert sql(old, "SELECT library_binding FROM request").scalar_one() is None


@pytest.fixture
def library(old):
    migrate(old, "0020_stack_library")
    sql(
        old,
        "INSERT INTO library_release (digest,version,content,state,revision,created_by) "
        "VALUES (:d,'v1','{}','draft',1,'owner')",
        d=D,
    )
    sql(
        old,
        "INSERT INTO library_item (release_digest,item_id,item_digest,kind,source_digests,parent_digests) "
        "VALUES (:d,'item',:e,'rule','[]','[]')",
        d=D,
        e=E,
    )
    return old


@pytest.mark.parametrize(
    "column,value,name",
    [
        ("digest", "A" * 64, "digest"),
        ("receipt_digest", "a" * 63, "receipt_digest"),
        ("revision", 0, "revision"),
        ("state", "other", "state"),
        ("state", "verified", "receipt_required"),
        ("content", "[]", "content"),
        ("created_by", "missing", "fk:created_by"),
    ],
)
def test_release_constraints(library, column, value, name):
    constraint = f"fk_library_release_{name[3:]}" if name.startswith("fk:") else f"ck_library_release_{name}"
    expression = "CAST(:value AS jsonb)" if column == "content" else ":value"
    # INSERT tách khỏi trigger bất biến để kiểm đúng tên CHECK/FK.
    values = dict(
        digest=":d", version="'v2'", content="'{}'", state="'draft'", revision="1", created_by="'owner'"
    )
    if value == "other":
        values["receipt_digest"] = "'" + D + "'"
    values[column] = expression
    reject(
        library,
        constraint,
        f"INSERT INTO library_release ({','.join(values)}) VALUES ({','.join(values.values())})",
        value=value,
        d=E,
    )


def test_release_approval_receipt_and_immutability(library):
    conn = library
    sql(
        conn,
        "UPDATE library_release SET state='verified',receipt_digest=:e,revision=9223372036854775807",
        e=E,
    )
    sql(conn, "UPDATE library_release SET state='verified',receipt_digest=:e,revision=2", e=E)
    reject(conn, "ck_library_release_approval", "UPDATE library_release SET state='approved'")
    reject(conn, "ck_library_release_approval", "UPDATE library_release SET approved_by='owner'")
    reject(
        conn,
        "fk_library_release_approved_by",
        "UPDATE library_release SET state='approved',approved_by='missing',approved_at=now()",
    )
    sql(conn, "UPDATE library_release SET state='approved',approved_by='owner',approved_at=now(),revision=3")
    for change in (
        "content='[]'",
        "digest='" + E + "'",
        "version='v9'",
        "created_by='other'",
        "created_at=created_at+interval '1 second'",
    ):
        reject(conn, "ck_library_release_immutable", "UPDATE library_release SET " + change)
    reject(conn, "ck_library_release_immutable", "DELETE FROM library_release")
    with pytest.raises(IntegrityError) as error, conn.begin_nested():
        command.downgrade(alembic_config(conn), "0019_ask_manager")
    assert constraint(error.value) == "ck_library_downgrade_history"
    reject(
        conn,
        "ck_library_release_approval_immutable",
        "UPDATE library_release SET state='draft',approved_by=NULL,approved_at=NULL",
    )
    reject(
        conn,
        "ck_library_release_approval_immutable",
        "UPDATE library_release SET approved_at=approved_at+interval '1 second'",
    )


@pytest.mark.parametrize(
    "table,column,value,name",
    [
        ("library_item", "release_digest", "c" * 64, "fk_library_item_release_digest"),
        ("library_item", "release_digest", "g" * 64, "ck_library_item_release_digest"),
        ("library_item", "item_digest", "a" * 65, "ck_library_item_item_digest"),
        ("library_item", "kind", "unknown", "ck_library_item_kind"),
        ("library_item", "source_digests", {}, "ck_library_item_source_digests"),
        ("library_item", "source_digests", [None], "ck_library_item_source_digests"),
        ("library_item", "source_digests", ["A" * 64], "ck_library_item_source_digests"),
        ("library_item", "parent_digests", {}, "ck_library_item_parent_digests"),
        ("library_item", "parent_digests", [[D]], "ck_library_item_parent_digests"),
        ("library_item", "parent_digests", ["b" * 63], "ck_library_item_parent_digests"),
        ("library_revocation", "source_digest", "a" * 63, "ck_library_revocation_source_digest"),
        ("library_revocation", "revision", 0, "ck_library_revocation_revision"),
        ("library_revocation", "reason", "unknown", "ck_library_revocation_reason"),
        ("library_revocation", "actor_id", "missing", "fk_library_revocation_actor_id"),
        ("library_use", "project_id", "q", "fk_library_use_project_id_attempt_id"),
        ("library_use", "attempt_id", "missing", "fk_library_use_project_id_attempt_id"),
        ("library_use", "release_digest", "g" * 64, "ck_library_use_release_digest"),
        ("library_use", "item_digest", D, "fk_library_use_release_digest_item_id_item_digest"),
        ("library_use", "item_digest", "A" * 64, "ck_library_use_item_digest"),
        ("project_library_binding", "project_id", "missing", "fk_project_library_binding_project_id"),
        ("project_library_binding", "revision", 0, "ck_project_library_binding_revision"),
        ("project_library_binding", "scopes", {}, "ck_project_library_binding_scopes"),
        ("project_library_binding", "confirmed_by", "missing", "fk_project_library_binding_confirmed_by"),
    ],
)
def test_named_constraints(library, table, column, value, name):
    from datetime import UTC, datetime

    from sqlalchemy import insert

    from aegisflow.db import tables as t

    bases = {
        "library_item": dict(
            release_digest=D,
            item_id="new",
            item_digest=E,
            kind="case",
            source_digests=[D],
            parent_digests=[E],
        ),
        "library_revocation": dict(source_digest=D, revision=1, reason="outdated", actor_id="owner"),
        "library_use": dict(
            project_id="p", attempt_id="attempt", release_digest=D, item_id="item", item_digest=E
        ),
        "project_library_binding": dict(
            project_id="p", revision=1, scopes=[], confirmed_by="owner", confirmed_at=datetime.now(UTC)
        ),
    }
    target = t.metadata.tables[table]
    # Cùng cấu trúc hợp lệ được nhận trước khi thử biến thể sai.
    with library.begin_nested() as savepoint:
        library.execute(insert(target).values(**bases[table]))
        savepoint.rollback()
    with pytest.raises(IntegrityError) as error, library.begin_nested():
        library.execute(insert(target).values(**(bases[table] | {column: value})))
    assert constraint(error.value) == name


def test_unique_keys_and_kind_edges(library):
    for kind in get_args(LibraryKind):
        sql(library, "INSERT INTO library_item VALUES (:d,:kind,:e,:kind,'[]','[]')", d=D, e=E, kind=kind)
    reject(
        library,
        "pk_library_item",
        "INSERT INTO library_item VALUES (:d,'item',:e,'rule','[]','[]')",
        d=D,
        e=E,
    )
    reject(
        library,
        "pk_library_release",
        "INSERT INTO library_release "
        "(digest,version,content,state,revision,created_by) VALUES (:d,'other','{}','draft',1,'owner')",
        d=D,
    )
    reject(
        library,
        "uq_library_release_version",
        "INSERT INTO library_release "
        "(digest,version,content,state,revision,created_by) VALUES (:e,'v1','{}','draft',1,'owner')",
        e=E,
    )


def test_json_byte_limits_and_request_binding(library):
    # jsonb::text thêm 9 byte quanh giá trị chuỗi trong object và 4 byte trong array.
    sql(
        library,
        "INSERT INTO library_release (digest,version,content,state,revision,created_by) "
        "VALUES (:e,'large',jsonb_build_object('x',repeat('x',8388608-9)),'draft',1,'owner')",
        e=E,
    )
    assert sql(
        library,
        "SELECT pg_column_size(content)<octet_length(content::text) FROM library_release WHERE digest=:e",
        e=E,
    ).scalar_one()
    reject(
        library,
        "ck_library_release_content_size",
        "INSERT INTO library_release "
        "(digest,version,content,state,revision,created_by) "
        "VALUES (:d,'too-large',jsonb_build_object('x',repeat('x',8388608-8)),'draft',1,'owner')",
        d="c" * 64,
    )
    sql(
        library,
        "INSERT INTO project_library_binding VALUES ('p',9223372036854775807,"
        "jsonb_build_array(repeat('x',1048576-4)),'owner',now())",
    )
    reject(
        library,
        "ck_project_library_binding_scopes_size",
        "INSERT INTO project_library_binding "
        "VALUES ('q',1,jsonb_build_array(repeat('x',1048576-3)),'owner',now())",
    )
    reject(library, "ck_request_library_binding_immutable", "UPDATE request SET library_binding='{}'")
    reject(
        library,
        "ck_request_library_binding",
        "INSERT INTO request "
        "(project_id,id,key,title,workflow,status,library_binding) "
        "VALUES ('p','invalid','REQ-2','Demo','feature','running','[]')",
    )
    sql(
        library,
        "INSERT INTO request (project_id,id,key,title,workflow,status,library_binding) "
        "VALUES ('p','bound','REQ-2','Demo','feature','running','{}')",
    )
    sql(library, "UPDATE request SET library_binding=library_binding")
    reject(
        library,
        "ck_request_library_binding_immutable",
        "UPDATE request SET library_binding=NULL WHERE id='bound'",
    )
    reject(
        library,
        "ck_request_library_binding_immutable",
        "UPDATE request SET library_binding=jsonb_build_object('x',1) WHERE id='bound'",
    )


def test_revocation_escalation_keeps_append_only_audit(library):
    sql(library, "INSERT INTO actor (id,kind,name) VALUES ('reviewer','owner','Reviewer')")
    sql(
        library,
        "INSERT INTO library_revocation (source_digest,reason,revision,actor_id,created_at) "
        "VALUES (:d,'outdated',1,'owner','2026-12-26T00:00:00Z')",
        d=D,
    )
    reject(library, "ck_library_revocation_step", "UPDATE library_revocation SET reason='rights'")
    sql(
        library,
        "UPDATE library_revocation SET reason='rights',revision=2,actor_id='reviewer',"
        "created_at='2026-12-27T00:00:00Z'",
    )
    assert sql(
        library,
        "SELECT detail->>'reason',detail->>'revision',actor_id,"
        "to_char(at AT TIME ZONE 'UTC','YYYY-MM-DD') FROM audit_log "
        "WHERE action='library.revocation' ORDER BY id",
    ).all() == [("outdated", "1", "owner", "2026-12-26"), ("rights", "2", "reviewer", "2026-12-27")]
    reject(
        library, "ck_library_revocation_step", "UPDATE library_revocation SET reason='outdated',revision=3"
    )
    reject(library, "ck_library_revocation_step", "UPDATE library_revocation SET revision=3")
    reject(library, "ck_library_revocation_immutable", "DELETE FROM library_revocation")
    reject(library, "ck_library_audit_immutable", "DELETE FROM audit_log WHERE action='library.revocation'")
    reject(
        library,
        "ck_library_audit_immutable",
        "UPDATE audit_log SET detail='{}' WHERE action='library.revocation'",
    )


CLOSURE = """
WITH RECURSIVE closure(digest) AS (
  SELECT CAST(:source AS text)
  UNION
  SELECT i.item_digest FROM library_item i JOIN closure c
    ON i.source_digests @> jsonb_build_array(c.digest)
    OR i.parent_digests @> jsonb_build_array(c.digest)
)
SELECT DISTINCT digest FROM closure
"""


def test_closure_three_levels_cross_release_loop_and_explain(library):
    sql(
        library,
        "INSERT INTO library_release (digest,version,content,state,revision,created_by) "
        "VALUES (:e,'v2','{}','draft',1,'owner')",
        e=E,
    )
    chain = ("1" * 64, "2" * 64, "3" * 64)
    for n, digest in enumerate(chain):
        sql(
            library,
            "INSERT INTO library_item VALUES (:release,:id,:digest,'case',CAST(:sources AS jsonb),"
            "CAST(:parents AS jsonb))",
            release=(D, E, D)[n],
            id=f"copy-{n}",
            digest=digest,
            sources=json.dumps([D] if n == 0 else []),
            parents=json.dumps([chain[n - 1]]),
        )
    assert set(sql(library, CLOSURE, source=D).scalars()) == {D, *chain}
    sql(
        library,
        "INSERT INTO library_item SELECT :d,'bulk-'||n,md5(n::text)||md5(n::text),'rule',"
        "jsonb_build_array(md5(n::text)||md5(n::text)),jsonb_build_array(md5((-n)::text)||md5((-n)::text)) "
        "FROM generate_series(1,20000) n",
        d=D,
    )
    sql(
        library,
        "INSERT INTO library_release (digest,version,content,state,revision,created_by) "
        "SELECT md5(n::text)||md5(n::text),'bulk-'||n,'{}','draft',1,'owner' FROM generate_series(1,20000) n",
    )
    sql(
        library,
        "INSERT INTO library_use SELECT 'p','attempt',release_digest,item_id,item_digest,now() "
        "FROM library_item",
    )
    print("PostgreSQL", sql(library, "SHOW server_version").scalar_one())
    sql(library, "ANALYZE library_item")
    sql(library, "ANALYZE library_release")
    sql(library, "ANALYZE library_use")
    queries = (
        (
            "SELECT digest FROM library_release ORDER BY created_at,digest LIMIT 20",
            {},
            "ix_library_release_created_at_digest",
        ),
        (CLOSURE, {"source": D}, ("ix_library_item_source_digests", "ix_library_item_parent_digests")),
        (
            "SELECT u.attempt_id FROM library_use u JOIN attempt a ON (a.project_id,a.id)="
            "(u.project_id,u.attempt_id) WHERE u.item_digest=:e AND a.ended_at IS NULL",
            {"e": E},
            "ix_library_use_item_digest_project_id_attempt_id",
        ),
    )
    use_query, use_values, _ = queries[-1]
    assert sql(library, use_query, **use_values).scalars().all() == ["attempt"]
    sql(library, "UPDATE attempt SET ended_at=now()")
    assert sql(library, use_query, **use_values).all() == []
    sql(library, "UPDATE attempt SET ended_at=NULL")
    for query, values, index in queries:
        plan = "\n".join(sql(library, "EXPLAIN (ANALYZE, BUFFERS) " + query, **values).scalars())
        indexes = (index,) if isinstance(index, str) else index
        assert all(name in plan for name in indexes)
        print(plan)


def test_use_and_item_history_and_primary_keys(library):
    use = "INSERT INTO library_use VALUES ('p','attempt',:d,'item',:e,now())"
    sql(library, use, d=D, e=E)
    reject(library, "pk_library_use", use, d=D, e=E)
    reject(library, "ck_library_use_immutable", "DELETE FROM library_use")
    reject(library, "ck_library_use_immutable", "UPDATE library_use SET created_at=now()")
    reject(library, "ck_library_item_immutable", "DELETE FROM library_item")
    reject(library, "ck_library_item_immutable", "UPDATE library_item SET parent_digests='[]'")
    reject(library, "fk_library_use_project_id_attempt_id", "DELETE FROM attempt")
    with pytest.raises(IntegrityError) as error, library.begin_nested():
        command.downgrade(alembic_config(library), "0019_ask_manager")
    assert constraint(error.value) == "ck_library_downgrade_history"
    for name, query in (
        (
            "pk_project_library_binding",
            "INSERT INTO project_library_binding VALUES ('p',1,'[]','owner',now())",
        ),
        ("pk_library_revocation", "INSERT INTO library_revocation VALUES (:d,'rights',1,'owner',now())"),
    ):
        sql(library, query, d=D)
        reject(library, name, query, d=D)


@pytest.mark.parametrize(
    "evidence",
    [
        "INSERT INTO library_revocation VALUES (:d,'rights',1,'owner',now())",
        "INSERT INTO project_library_binding VALUES ('p',1,'[]','owner',now())",
        "INSERT INTO request (project_id,id,key,title,workflow,status,library_binding) "
        "VALUES ('p','bound','REQ-2','Demo','feature','running','{}')",
    ],
)
def test_downgrade_refuses_each_kind_of_evidence(library, evidence):
    sql(library, evidence, d=D)
    with pytest.raises(IntegrityError) as error, library.begin_nested():
        command.downgrade(alembic_config(library), "0019_ask_manager")
    assert constraint(error.value) == "ck_library_downgrade_history"


def test_models_match_migration_in_same_database(old):
    from alembic.autogenerate import compare_metadata
    from alembic.runtime.migration import MigrationContext

    from aegisflow.db import tables as t

    # Model luôn ở bản mới nhất, nên so với migration cuối.
    migrate(old)
    context = MigrationContext.configure(
        old,
        opts={
            "compare_type": True,
            "compare_server_default": True,
            "include_name": lambda name, type_, parent: (
                type_ != "table" or not name.startswith("procrastinate_")
            ),
        },
    )
    assert compare_metadata(context, t.metadata) == []
    migrated = schema_report(old)
    sql(old, "CREATE SCHEMA library_models")
    sql(old, "SET LOCAL search_path TO library_models")
    t.metadata.create_all(old)
    modelled = schema_report(old)
    assert modelled.tables == migrated.tables
    assert (
        tuple(value.replace("library_models.", "library_upgrade.") for value in modelled.constraints)
        == migrated.constraints
    )


def test_item_three_column_unique_target(library):
    # PK hai cột che lỗi trùng ba cột; cô lập UNIQUE trong schema thử rồi khôi phục.
    with library.begin_nested() as savepoint:
        sql(library, "ALTER TABLE library_item DROP CONSTRAINT pk_library_item")
        reject(
            library,
            "uq_library_item_release_digest_item_id_item_digest",
            "INSERT INTO library_item VALUES (:d,'item',:e,'rule','[]','[]')",
            d=D,
            e=E,
        )
        savepoint.rollback()
