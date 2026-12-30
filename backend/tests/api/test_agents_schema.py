"""Schema Registry: nâng cấp giữ nguyên dữ liệu và ràng buộc tại PostgreSQL."""

import json
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy.exc import IntegrityError

from aegisflow.contracts.artifacts import Lessons
from aegisflow.db.migrate import alembic_config, migrate, schema_report
from aegisflow.evaluation.subject import Subject
from aegisflow.orchestration.registry import load_registry
from tests.api.test_accounts_schema import _constraint, _race, _sql

SUBJECT = Subject(
    configuration="a" * 64, prompts="a" * 64, skills="1" * 64, compiler="2" * 64, extractor="1", models=()
)
VERSION = SUBJECT.version
OTHER = "b" * 64


@pytest.fixture
def legacy(engine):
    with engine.connect() as conn, conn.begin():
        _sql(conn, "CREATE SCHEMA agents_upgrade")
        _sql(conn, "SET LOCAL search_path TO agents_upgrade")
        migrate(conn, "0017_accounts_quota")
        _sql(conn, "INSERT INTO project (id,name) VALUES ('p','Demo'),('q','Other')")
        _sql(conn, "INSERT INTO actor (id,kind,name) VALUES ('owner','owner','Owner')")
        _sql(
            conn,
            "INSERT INTO request (project_id,id,key,title,workflow,status) "
            "VALUES ('p','r','REQ-1','Demo','feature','running')",
        )
        stage = next(iter(load_registry(Path(__file__).resolve().parents[3]).stages))
        _sql(
            conn,
            "INSERT INTO stage_run (project_id,id,request_id,stage_id,scope,revision,status) "
            "VALUES ('p','run','r',:stage,'request',1,'running')",
            stage=stage,
        )
        for generation, identifier in enumerate(("finished", "running")):
            _sql(
                conn,
                "INSERT INTO attempt (project_id,id,request_id,stage_run_id,generation,"
                "policy_epoch,ended_at,subject_version) VALUES ('p',:id,'r','run',:generation,0,"
                "CASE WHEN :id='finished' THEN now() ELSE NULL END,:version)",
                id=identifier,
                generation=generation,
                version=VERSION,
            )
        content = {
            "lessons": [{"text": "Demo", "scope": "project", "evidence": ["artifact"]}],
            "proposals": [{"target": "prompt", "change": "Demo"}],
        }
        _sql(
            conn,
            "INSERT INTO artifact (project_id,id,request_id,stage_run_id,attempt_id,kind,"
            "schema_version,scope,base_sha,snapshot_id,sha256,blob_sha256,size_bytes,media_type,"
            "content,producer) VALUES ('p','lessons','r','run','finished','lessons',1,'request',"
            ":digest,'snapshot',:digest,:digest,0,'application/json',CAST(:content AS jsonb),'learn')",
            digest=VERSION,
            content=json.dumps(content),
        )
        for revision in (1, 2):
            _sql(
                conn,
                "INSERT INTO evaluation_version (scope,revision,subject_version,subject,"
                "action,profile,reason,actor_id,command_key) VALUES ('global',:revision,:version,"
                "CAST(:subject AS jsonb),'activate','test','Test','owner',:key)",
                revision=revision,
                version=VERSION,
                key=f"command-{revision}",
                subject=SUBJECT.model_dump_json(),
            )
        yield conn
        conn.rollback()


def _rows(conn, name):
    return _sql(conn, f"SELECT to_jsonb(t) FROM {name} t ORDER BY 1").scalars().all()


def test_upgrade_preserves_0017_rows_and_downgrade(legacy):
    conn = legacy
    before_schema = schema_report(conn)
    footprint = """
        SELECT proname, pg_get_functiondef(oid) FROM pg_proc
        WHERE pronamespace=current_schema()::regnamespace
        UNION ALL SELECT tgname, pg_get_triggerdef(t.oid)
        FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
        WHERE c.relnamespace=current_schema()::regnamespace AND NOT tgisinternal ORDER BY 1,2
    """
    before_footprint = _sql(conn, footprint).all()
    names = ("request", "stage_run", "attempt", "artifact", "evaluation_version")
    old = {name: _rows(conn, name) for name in names}
    migrate(conn, "0018_agent_registry")
    for name, rows in old.items():
        current = _rows(conn, name)
        assert [
            {key: row[key] for key in original} for row, original in zip(current, rows, strict=True)
        ] == rows
    assert _sql(conn, "SELECT agent_version FROM request").scalar() is None
    assert _sql(conn, "SELECT executor,outcome FROM attempt ORDER BY id").all() == [
        ("unknown", None),
        ("unknown", None),
    ]
    assert (
        _sql(conn, "SELECT snapshot_version,share_confirmation,unevaluated FROM evaluation_version").all()
        == [(None, None, None)] * 2
    )
    assert Lessons.model_validate(_rows(conn, "artifact")[0]["content"])
    command.downgrade(alembic_config(conn), "0017_accounts_quota")
    assert schema_report(conn) == before_schema
    assert _sql(conn, footprint).all() == before_footprint
    assert {name: _rows(conn, name) for name in names} == old
    migrate(conn, "0018_agent_registry")


@pytest.fixture
def registry(legacy):
    migrate(legacy, "0018_agent_registry")
    for version in (VERSION, OTHER):
        _sql(
            legacy,
            "INSERT INTO agent_snapshot (version,base_version,content_digest,content,"
            "subject,origin) VALUES (:v,:v,:v,'{}','{}','installed')",
            v=version,
        )
    _sql(
        legacy,
        "INSERT INTO agent_draft (id,base_version,changes,author_id) VALUES ('draft',:v,'{}','owner')",
        v=VERSION,
    )
    return legacy


def _proposal(conn, identifier="proposal", project: str | None = "p", fingerprint=VERSION):
    _sql(
        conn,
        "INSERT INTO agent_proposal (id,project_id,role,item,change,reason,subject_version,"
        "fingerprint) VALUES (:id,:p,'developer','prompt','{}','Test',:v,:f)",
        id=identifier,
        p=project,
        v=VERSION,
        f=fingerprint,
    )


def _reject(conn, sql, constraint, **values):
    with pytest.raises(IntegrityError) as error, conn.begin_nested():
        _sql(conn, sql, **values)
    assert _constraint(error.value) == constraint


def test_snapshot_and_request_pin_are_immutable(registry):
    conn = registry
    _reject(conn, "UPDATE agent_snapshot SET content='{}'", "ck_agent_snapshot_immutable")
    _reject(conn, "DELETE FROM agent_snapshot", "ck_agent_snapshot_immutable")
    _reject(conn, "UPDATE request SET agent_version=:v", "fk_request_agent_version", v="c" * 64)
    _sql(conn, "UPDATE request SET agent_version=:v", v=VERSION)
    _sql(conn, "UPDATE request SET title='Changed', agent_version=:v", v=VERSION)
    for value in (OTHER, None):
        _reject(conn, "UPDATE request SET agent_version=:v", "ck_request_agent_version_immutable", v=value)


def test_evaluation_snapshot_must_use_subject_identity(registry):
    conn = registry
    statement = (
        "INSERT INTO evaluation_version (scope,revision,subject_version,subject,action,"
        "profile,reason,actor_id,command_key,snapshot_version,share_confirmation,unevaluated) "
        "VALUES ('global',3,:v,'{}','activate','test','Test','owner','third',:s,'{}',true)"
    )
    _reject(conn, statement, "ck_evaluation_version_snapshot_version", v=VERSION, s=OTHER)
    _sql(conn, statement, v=VERSION, s=VERSION)


def test_outcome_requires_ended_attempt_and_executor_enum(registry):
    conn = registry
    for executor in ("real", "simulated", "machine", "unknown"):
        _sql(conn, "UPDATE attempt SET executor=:e", e=executor)
    for outcome in ("passed", "failed", "cancelled", "quota"):
        _reject(
            conn, "UPDATE attempt SET outcome=:o WHERE id='running'", "ck_attempt_outcome_ended", o=outcome
        )
        _sql(conn, "UPDATE attempt SET executor='real',outcome=:o WHERE id='finished'", o=outcome)
    _reject(conn, "UPDATE attempt SET executor='other'", "ck_attempt_executor")
    _reject(conn, "UPDATE attempt SET outcome='other' WHERE id='finished'", "ck_attempt_outcome")


def test_proposal_evidence_scope_checks_both_sides(registry):
    conn = registry
    _proposal(conn)
    evidence = (
        "INSERT INTO agent_proposal_evidence (proposal_id,project_id,kind,source_id,"
        "source_digest) VALUES ('proposal',:p,'learn','source',:v)"
    )
    _reject(conn, evidence, "ck_agent_proposal_evidence_project", p="q", v=VERSION)
    _sql(conn, evidence, p="p", v=VERSION)
    _reject(conn, evidence, "pk_agent_proposal_evidence", p="p", v=VERSION)
    _reject(conn, "UPDATE agent_proposal SET project_id='q'", "ck_agent_proposal_evidence_project")
    _reject(conn, "UPDATE agent_proposal_evidence SET project_id='q'", "ck_agent_proposal_evidence_project")


def test_shared_fingerprint_unique_and_project_scopes_separate(registry):
    conn = registry
    _proposal(conn, "shared", None)
    with pytest.raises(IntegrityError) as error, conn.begin_nested():
        _proposal(conn, "duplicate", None)
    assert _constraint(error.value) == "uq_agent_proposal_shared_fingerprint"
    _proposal(conn, "first", "p")
    _proposal(conn, "second", "q")
    with pytest.raises(IntegrityError) as error, conn.begin_nested():
        _proposal(conn, "duplicate-project", "p")
    assert _constraint(error.value) == "uq_agent_proposal_project_id_fingerprint"
    _sql(
        conn,
        "INSERT INTO agent_proposal_evidence (proposal_id,project_id,kind,source_id,"
        "source_digest) VALUES ('shared','q','ask','source',:v)",
        v=VERSION,
    )


@pytest.mark.parametrize(
    ("sql", "constraint"),
    [
        ("UPDATE agent_draft SET checked_digest='" + VERSION + "'", "ck_agent_draft_check_pair"),
        ("UPDATE agent_draft SET check_result='{}'", "ck_agent_draft_check_pair"),
        ("UPDATE agent_draft SET changes='[]'", "ck_agent_draft_changes"),
        ("UPDATE agent_draft SET state='other'", "ck_agent_draft_state"),
        ("UPDATE agent_draft SET author_id='missing'", "fk_agent_draft_author_id"),
        ("UPDATE agent_draft SET base_version='" + OTHER + "x'", "fk_agent_draft_base_version"),
        (
            "INSERT INTO agent_draft_source (draft_id,project_id,kind,source_id,source_digest) "
            "VALUES ('draft','missing','learn','source','" + VERSION + "')",
            "fk_agent_draft_source_project_id",
        ),
    ],
)
def test_draft_constraints(registry, sql, constraint):
    _reject(registry, sql, constraint)


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("version", "invalid"),
        ("base_version", "invalid"),
        ("content_digest", "invalid"),
        ("content", "[]"),
        ("subject", "[]"),
        ("origin", "other"),
    ],
)
def test_snapshot_named_constraints(registry, column, value):
    values = dict(
        version="c" * 64,
        base_version=VERSION,
        content_digest=VERSION,
        content="{}",
        subject="{}",
        origin="edited",
    )
    values[column] = value
    _reject(
        registry,
        "INSERT INTO agent_snapshot (version,base_version,content_digest,content,"
        "subject,origin) VALUES (:version,:base_version,:content_digest,CAST(:content AS jsonb),"
        "CAST(:subject AS jsonb),:origin)",
        f"ck_agent_snapshot_{column}",
        **values,
    )


def test_evidence_racing_scope_change_never_crosses_projects(engine, db, make_project):
    first, second = make_project("first"), make_project("second")
    with engine.begin() as conn:
        _proposal(conn, "shared", None)
    results = _race(
        engine,
        [
            f"UPDATE agent_proposal SET project_id='{first}' WHERE id='shared'",
            "INSERT INTO agent_proposal_evidence (proposal_id,project_id,kind,source_id,"
            f"source_digest) VALUES ('shared','{second}','learn','source','{VERSION}')",
        ],
    )
    assert sorted(count for count, _ in results) == [0, 1]
    assert {name for _, name in results if name} == {"ck_agent_proposal_evidence_project"}
    with engine.connect() as conn:
        assert (
            _sql(
                conn,
                "SELECT count(*) FROM agent_proposal p JOIN agent_proposal_evidence e "
                "ON p.id=e.proposal_id WHERE p.project_id IS NOT NULL "
                "AND p.project_id <> e.project_id",
            ).scalar()
            == 0
        )
