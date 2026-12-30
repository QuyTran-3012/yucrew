"""Hợp đồng storage K19: dữ liệu cũ, ràng buộc và tranh chấp thật."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier

import pytest
from alembic import command
from psycopg import DatabaseError
from sqlalchemy import insert, text
from sqlalchemy.exc import IntegrityError

from aegisflow.db import tables
from aegisflow.db.migrate import alembic_config, migrate, schema_report
from aegisflow.orchestration.registry import load_registry
from tests.api.test_schema import _add, _attempt, _gate, _stage_run


def _constraint(error: IntegrityError) -> str:
    assert isinstance(error.orig, DatabaseError)
    return str(error.orig.diag.constraint_name)


def _sql(conn, sql, **values):
    return conn.execute(text(sql), values)


def _account(conn, identity=None):
    _sql(
        conn,
        "INSERT INTO runtime_account (id, provider, label, status, identity_key) "
        "VALUES ('account', 'openai', 'Demo', 'active', :identity)",
        identity=identity,
    )


@pytest.fixture
def seeded(engine, db, make_project, make_request):
    project = make_project("accounts")
    request = make_request(project)
    with engine.begin() as conn:
        _stage_run(
            conn,
            project,
            request,
            "run",
            status="queued",
            stage_id=next(iter(load_registry(Path(__file__).resolve().parents[3]).stages)),
            step_index=0,
        )
        _attempt(conn, project, "run", "attempt")
        _add(conn, tables.actor, id="account-owner", kind="owner", name="Owner")
        _account(conn)
    return project, request


def test_accounts_upgrade_preserves_0016_and_roundtrips_before_token_removal(engine):
    with engine.begin() as conn:
        _sql(conn, "CREATE SCHEMA accounts_upgrade")
        _sql(conn, "SET LOCAL search_path TO accounts_upgrade")
        migrate(conn, "0016_knowledge")
        before_schema = schema_report(conn)
        footprint_sql = """
          SELECT 'function', proname, pg_get_functiondef(oid) FROM pg_proc
          WHERE pronamespace=current_schema()::regnamespace
          UNION ALL SELECT 'trigger', tgname, pg_get_triggerdef(t.oid)
          FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
          WHERE c.relnamespace=current_schema()::regnamespace AND NOT tgisinternal
          ORDER BY 1,2,3
        """
        before_footprint = _sql(conn, footprint_sql).all()
        _sql(conn, "INSERT INTO project (id,name) VALUES ('p','Demo')")
        _sql(
            conn,
            "INSERT INTO request (project_id,id,key,title,workflow,status) "
            "VALUES ('p','r','REQ-1','Demo','feature','planning')",
        )
        _stage_run(
            conn,
            "p",
            "r",
            "run",
            status="queued",
            stage_id=next(iter(load_registry(Path(__file__).resolve().parents[3]).stages)),
            not_before=datetime.now(UTC),
        )
        _attempt(conn, "p", "run", "attempt")
        _gate(conn, "p", "r", "run")
        _sql(conn, "INSERT INTO actor (id,kind,name) VALUES ('owner','owner','Owner')")
        _sql(
            conn,
            "INSERT INTO approval (project_id,id,request_id,gate_run_id,gate,target_id,"
            "revision,digest,decision,actor_id) VALUES "
            "('p','approval','r','run','plan','plan',1,:digest,'approved','owner')",
            digest="a" * 64,
        )
        for provider in ("anthropic", "openai"):
            _sql(
                conn,
                "INSERT INTO runtime_account (id,provider,label,status) "
                "VALUES (:provider,:provider,'Demo','active')",
                provider=provider,
            )
        _sql(
            conn,
            "INSERT INTO runtime_profile (id,cli,cli_version,os,backend,binary_sha256) "
            "VALUES ('profile','codex','test','linux','test',:digest)",
            digest="b" * 64,
        )
        _sql(
            conn,
            "INSERT INTO runtime_attempt (project_id,attempt_id,profile_id,account_id,"
            "account_epoch,container_name) VALUES "
            "('p','attempt','profile','openai',1,'test')",
        )
        names = ("runtime_account", "runtime_attempt", "stage_run", "attempt", "gate", "approval", "request")
        old = {
            name: _sql(conn, f"SELECT to_jsonb(t) FROM {name} t ORDER BY 1").scalars().all() for name in names
        }
        for _ in range(2):
            migrate(conn, "0025_github_token_draft")
            assert (
                _sql(conn, "SELECT kind FROM runtime_account WHERE id='anthropic'").scalar() == "setup_token"
            )
            assert _sql(conn, "SELECT kind FROM runtime_account WHERE id='openai'").scalar() is None
            for name, rows in old.items():
                current = _sql(conn, f"SELECT to_jsonb(t) FROM {name} t ORDER BY 1").scalars().all()
                assert [
                    {key: row[key] for key in original} for row, original in zip(current, rows, strict=True)
                ] == rows
            command.downgrade(alembic_config(conn), "0016_knowledge")
            assert schema_report(conn) == before_schema
            assert _sql(conn, footprint_sql).all() == before_footprint
        _sql(conn, "SET LOCAL search_path TO public")
        _sql(conn, "DROP SCHEMA accounts_upgrade CASCADE")


@pytest.mark.parametrize(
    ("statement", "constraint"),
    [
        (
            "UPDATE runtime_account SET kind='chatgpt', provider='anthropic'",
            "ck_runtime_account_kind_provider",
        ),
        ("UPDATE runtime_account SET custom_origin='https://demo.invalid'", "ck_runtime_account_custom_pair"),
        (
            ("UPDATE runtime_account SET kind='api_key',custom_origin='http://demo.invalid',api_path='/v1'"),
            "ck_runtime_account_custom_origin",
        ),
        (
            (
                "UPDATE runtime_account SET "
                "kind='api_key',custom_origin='https://u@demo.invalid',api_path='/v1'"
            ),
            "ck_runtime_account_custom_origin",
        ),
        (
            (
                "UPDATE runtime_account SET "
                "kind='api_key',custom_origin='https://demo.invalid?q=x',api_path='/v1'"
            ),
            "ck_runtime_account_custom_origin",
        ),
        (
            (
                "UPDATE runtime_account SET "
                "kind='api_key',custom_origin='https://demo.invalid#x',api_path='/v1'"
            ),
            "ck_runtime_account_custom_origin",
        ),
        (
            ("UPDATE runtime_account SET kind='chatgpt',custom_origin='https://demo.invalid',api_path='/v1'"),
            "ck_runtime_account_custom_pair",
        ),
        ("UPDATE runtime_account SET auth_style='bearer'", "ck_runtime_account_auth_style"),
        ("UPDATE runtime_account SET needs_signin_at=now()", "ck_runtime_account_signin_pair"),
        ("UPDATE runtime_account SET revision=0", "ck_runtime_account_revision"),
        (
            "INSERT INTO runtime_account_draft "
            "(id,owner_id,account_id,purpose,fingerprint,form,credential_version,expires_at) "
            "VALUES ('old-form','account-owner','account','check','fingerprint',"
            "'{\"cheap_model\":\"old\"}', '1',now()+interval '5 minutes')",
            "ck_runtime_account_draft_form",
        ),
        ("UPDATE request SET route_rule_version='',route_rules='{}'", "ck_request_route_rule_version"),
        ("UPDATE runtime_account SET credential_version=''", "ck_runtime_account_credential_version"),
        ("UPDATE runtime_account SET probe_lease_expires_at=now()", "ck_runtime_account_probe_pair"),
        ("UPDATE runtime_account SET next_try_at=now()", "ck_runtime_account_quota_pair"),
        ("INSERT INTO runtime_cli_settings (cli) VALUES ('other')", "ck_runtime_cli_settings_cli"),
        (
            (
                "INSERT INTO runtime_account_model "
                "(account_id,model,status,source,checked_at) VALUES "
                "('account','demo','wrong','fixture',now())"
            ),
            "ck_runtime_account_model_status",
        ),
        ("UPDATE request SET route_rule_version='v1'", "ck_request_route_rule_pair"),
        (
            "INSERT INTO runtime_account_import (provider) VALUES ('other')",
            "ck_runtime_account_import_provider",
        ),
    ],
)
def test_accounts_named_constraints(engine, seeded, statement, constraint):
    with engine.begin() as conn:
        with pytest.raises(IntegrityError) as error:
            _sql(conn, statement)
        assert _constraint(error.value) == constraint


def _race(engine, statements):
    barrier = Barrier(2, timeout=10)

    def compete(statement):
        try:
            with engine.begin() as conn:
                _sql(conn, "SET LOCAL lock_timeout='5s'")
                barrier.wait()
                count = _sql(conn, statement).rowcount
                return count, None
        except IntegrityError as error:
            assert isinstance(error.orig, DatabaseError)
            assert error.orig.sqlstate != "40P01"
            return 0, _constraint(error)

    with ThreadPoolExecutor(max_workers=2) as pool:
        return list(pool.map(compete, statements))


def test_only_one_attempt_acquires_probe(engine, seeded):
    project, _ = seeded
    with engine.begin() as conn:
        _sql(
            conn,
            (
                "INSERT INTO attempt (project_id,id,request_id,stage_run_id,generation,polic"
                "y_epoch) SELECT project_id,'second',request_id,stage_run_id,1,0 FROM attemp"
                "t WHERE id='attempt'"
            ),
        )
    statements = [
        f"UPDATE runtime_account SET probe_project_id='{project}',probe_attempt_id='{attempt}',"
        "probe_lease_expires_at=now()+interval '1 minute' "
        "WHERE id='account' AND probe_attempt_id IS NULL"
        for attempt in ("attempt", "second")
    ]
    assert sorted(count for count, _ in _race(engine, statements)) == [0, 1]
    with engine.begin() as conn:
        _sql(conn, "UPDATE runtime_account SET probe_lease_expires_at=now()-interval '1 second'")
        assert (
            _sql(
                conn, statements[1].replace("probe_attempt_id IS NULL", "probe_lease_expires_at < now()")
            ).rowcount
            == 1
        )


def _session(session_id):
    return (
        "INSERT INTO runtime_signin_session (id,owner_id,cli,method,label,state,expires_at) "
        f"VALUES ('{session_id}','account-owner','codex','device','Demo','starting',"
        "now()+interval '15 minutes')"
    )


def test_only_one_open_signin_session(engine, seeded):
    results = _race(engine, [_session("one"), _session("two")])
    assert sorted(count for count, _ in results) == [0, 1]
    assert {name for _, name in results if name} == {"uq_runtime_signin_session_open"}
    with engine.begin() as conn:
        _sql(conn, "UPDATE runtime_signin_session SET state='cancelled',revision=revision+1")
        _sql(conn, _session("three"))


def test_signin_method_is_bound_and_valid(engine, seeded):
    with engine.begin() as conn:
        _sql(conn, _session("method"))
        assert _sql(conn, "SELECT method FROM runtime_signin_session").scalar_one() == "device"
    for value in ("paste", "browser"):
        with engine.begin() as conn, pytest.raises(IntegrityError):
            _sql(conn, "UPDATE runtime_signin_session SET method=:method", method=value)


def test_identity_stored_once_among_non_revoked(engine, seeded):
    statements = [
        "INSERT INTO runtime_account (id,provider,label,status,kind,identity_key) "
        f"VALUES ('{name}','openai','Demo','active','chatgpt','opaque-demo')"
        for name in ("one", "two")
    ]
    results = _race(engine, statements)
    assert sorted(count for count, _ in results) == [0, 1]
    assert {name for _, name in results if name} == {"uq_runtime_account_identity"}
    with engine.begin() as conn:
        _sql(
            conn,
            ("UPDATE runtime_account SET status='revoked',revoked_at=now() WHERE identity_key IS NOT NULL"),
        )
        _sql(conn, statements[0].replace("'one'", "'three'"))


def test_quota_evidence_is_immutable(engine, seeded):
    project, _ = seeded
    with engine.begin() as conn:
        _sql(
            conn,
            "INSERT INTO attempt_quota_outcome (project_id,attempt_id,generation,kind,"
            "source_code,account_id,account_epoch) VALUES "
            "(:p,'attempt',0,'quota','quota_exhausted','account',1)",
            p=project,
        )
    for statement in (
        "UPDATE attempt_quota_outcome SET kind='rate_limit'",
        "DELETE FROM attempt_quota_outcome",
    ):
        with engine.begin() as conn:
            with pytest.raises(IntegrityError) as error:
                _sql(conn, statement)
            assert _constraint(error.value) == "ck_attempt_quota_outcome_immutable"


def test_route_is_pinned_before_runtime_and_immutable(engine, seeded):
    with engine.begin() as conn:
        _sql(
            conn,
            "UPDATE attempt SET "
            "cli='codex',model='demo',account_id='account',account_epoch=1,"
            "route_reason='first_available',route_rule_version='v1' WHERE id='attempt'",
        )
    for statement in ("UPDATE attempt SET model='changed'", "DELETE FROM attempt"):
        with engine.begin() as conn:
            with pytest.raises(IntegrityError) as error:
                _sql(conn, statement)
            assert _constraint(error.value) == "ck_attempt_route_immutable"


def test_signin_forward_only_and_ciphertext_pair(engine, seeded):
    with engine.begin() as conn:
        _sql(conn, _session("one"))
        _sql(conn, "UPDATE runtime_signin_session SET state='waiting',revision=2")
    for statement, constraint in (
        (
            "UPDATE runtime_signin_session SET state='starting',revision=3",
            "ck_runtime_signin_session_forward",
        ),
        (
            "UPDATE runtime_signin_session SET checked_link='http://demo.invalid'",
            "ck_runtime_signin_session_link",
        ),
        (
            "UPDATE runtime_signin_session SET pasted_code_ciphertext=decode('0102','hex')",
            "ck_runtime_signin_session_ciphertext_pair",
        ),
    ):
        with engine.begin() as conn:
            with pytest.raises(IntegrityError) as error:
                _sql(conn, statement)
            assert _constraint(error.value) == constraint


def test_draft_expiry_ciphertext_and_one_time_save(engine, seeded):
    now = datetime.now(UTC)
    values = dict(
        id="draft",
        owner_id="account-owner",
        revision=1,
        fingerprint="opaque-demo",
        encryption_key_id="worker-demo",
        credential_version="v1",
        credential_ciphertext=b"\x01\x02",
        form={},
        state="checked",
        result_code="ok",
        checked_revision=1,
        checked_fingerprint="opaque-demo",
        created_at=now,
        expires_at=now + timedelta(minutes=10),
    )
    with engine.begin() as conn:
        conn.execute(insert(tables.runtime_account_draft).values(**values))
    for change, constraint in (
        ({"expires_at": now + timedelta(minutes=11)}, "ck_runtime_account_draft_expiry"),
        ({"state": "saved"}, "ck_runtime_account_draft_ciphertext_cleared"),
        ({"encryption_key_id": None}, "ck_runtime_account_draft_ciphertext_pair"),
    ):
        with engine.begin() as conn:
            with pytest.raises(IntegrityError) as error:
                conn.execute(insert(tables.runtime_account_draft).values(**(values | {"id": "bad"} | change)))
            assert _constraint(error.value) == constraint
    with engine.begin() as conn:
        _sql(
            conn,
            "UPDATE runtime_account_draft SET state='saved',credential_ciphertext=NULL,"
            "encryption_key_id=NULL,consumed_at=now(),revision=2 WHERE id='draft'",
        )
    with engine.begin() as conn:
        with pytest.raises(IntegrityError) as error:
            _sql(conn, "UPDATE runtime_account_draft SET state='checked',revision=3")
        assert _constraint(error.value) == "ck_runtime_account_draft_forward"


def test_quota_consumption_marker_is_write_once(engine, seeded):
    project, request = seeded
    with engine.begin() as conn:
        _sql(
            conn,
            (
                "INSERT INTO attempt_quota_outcome "
                "(project_id,attempt_id,generation,kind,source_code,account_id,account_epoch)"
                " VALUES (:p,'attempt',0,'quota','quota_exhausted','account',1)"
            ),
            p=project,
        )
        for decision in ("one", "two"):
            _add(
                conn,
                tables.manager_decision,
                project_id=project,
                request_id=request,
                id=decision,
                code="quota",
                cause="quota",
                action="wait",
                remaining_retries=0,
                attempt_id="attempt",
            )
        _sql(conn, ("UPDATE attempt_quota_outcome SET consumed_by_decision_id='one',consumed_at=now()"))
    with engine.begin() as conn:
        with pytest.raises(IntegrityError) as error:
            _sql(conn, "UPDATE attempt_quota_outcome SET consumed_by_decision_id='two'")
        assert _constraint(error.value) == "ck_attempt_quota_outcome_immutable"


def test_logical_step_survives_new_run_and_keeps_tried_accounts(engine, seeded):
    project, request = seeded
    with engine.begin() as conn:
        _add(
            conn,
            tables.logical_step_account,
            project_id=project,
            request_id=request,
            step_index=0,
            stage_id=next(iter(load_registry(Path(__file__).resolve().parents[3]).stages)),
            pinned_cli="codex",
            pinned_account_id="account",
        )
        _add(
            conn,
            tables.logical_step_account_tried,
            project_id=project,
            request_id=request,
            step_index=0,
            round_no=1,
            account_id="account",
        )
        _stage_run(
            conn,
            project,
            request,
            "retry",
            status="queued",
            stage_id=next(iter(load_registry(Path(__file__).resolve().parents[3]).stages)),
            step_index=0,
            run_no=2,
        )
        assert _sql(conn, "SELECT pinned_cli,round_no,quota_retries FROM logical_step_account").one() == (
            "codex",
            1,
            0,
        )
        assert _sql(conn, "SELECT count(*) FROM logical_step_account_tried").scalar() == 1
    for statement, constraint in (
        ("UPDATE logical_step_account SET pinned_cli='claude'", "ck_logical_step_account_pinned"),
        ("DELETE FROM logical_step_account_tried", "ck_logical_step_account_tried_immutable"),
    ):
        with engine.begin() as conn:
            with pytest.raises(IntegrityError) as error:
                _sql(conn, statement)
            assert _constraint(error.value) == constraint


def test_gate_scope_null_empty_revision_and_approval_pin(engine, seeded):
    project, request = seeded
    with engine.begin() as conn:
        _gate(conn, project, request, "run")
        assert _sql(conn, "SELECT enabled_clis FROM gate").scalar() is None
        _sql(
            conn,
            (
                "UPDATE gate SET "
                "enabled_clis='{}',scope_digest=:digest,config_version='v1',scope_plan_version=1,revision=2"
            ),
            digest="a" * 64,
        )
        assert _sql(conn, "SELECT enabled_clis FROM gate").scalar() == []
        _sql(conn, "UPDATE gate SET enabled_clis=ARRAY['codex'],revision=3")
        _add(
            conn,
            tables.approval,
            project_id=project,
            id="approval",
            request_id=request,
            gate_run_id="run",
            gate="plan",
            target_id="plan",
            revision=1,
            digest="a" * 64,
            decision="approved",
            actor_id="account-owner",
            enabled_clis=["codex"],
            scope_digest="a" * 64,
            config_version="v1",
            scope_plan_version=1,
        )
    for statement, constraint in (
        ("UPDATE gate SET enabled_clis=ARRAY['claude']", "ck_gate_cli_scope_revision"),
        ("UPDATE approval SET enabled_clis=ARRAY['claude']", "ck_approval_cli_scope_immutable"),
    ):
        with engine.begin() as conn:
            with pytest.raises(IntegrityError) as error:
                _sql(conn, statement)
            assert _constraint(error.value) == constraint


def test_save_intent_bound_once_and_forward_only(engine, seeded):
    now = datetime.now(UTC)
    with engine.begin() as conn:
        _sql(
            conn,
            "INSERT INTO runtime_account (id,provider,label,status) VALUES (:id,'openai','Demo','active')",
            id="a" * 32,
        )
        _add(
            conn,
            tables.runtime_account_draft,
            id="draft",
            owner_id="account-owner",
            revision=1,
            fingerprint="opaque-demo",
            credential_version="v1",
            credential_ciphertext=b"\x01\x02",
            encryption_key_id="worker-demo",
            form={},
            state="checked",
            result_code="ok",
            checked_revision=1,
            checked_fingerprint="opaque-demo",
            created_at=now,
            expires_at=now + timedelta(minutes=10),
        )
        _sql(
            conn,
            (
                "INSERT INTO runtime_account_save_intent "
                "(id,draft_id,owner_id,draft_revision,draft_fingerprint,credential"
                "_version,target_account_id) "
                "VALUES ('intent','draft','account-owner',1,'opaque-demo','v1','aa"
                "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaa')"
            ),
        )
    for statement, constraint in (
        (
            (
                "INSERT INTO runtime_account_save_intent "
                "(id,draft_id,owner_id,draft_revision,draft_fingerprint,credential"
                "_version,target_account_id) "
                "VALUES ('wrong','draft','account-owner',1,'wrong','v1','aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa')"
            ),
            "ck_runtime_account_save_intent_check",
        ),
        (
            (
                "INSERT INTO runtime_account_save_intent "
                "(id,draft_id,owner_id,draft_revision,draft_fingerprint,credential"
                "_version,target_account_id) "
                "VALUES ('duplicate','draft','account-owner',1,'opaque-demo','v1',"
                "'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa')"
            ),
            "uq_runtime_account_save_intent_draft_id",
        ),
        ("DELETE FROM runtime_account_save_intent", "ck_runtime_account_save_intent_kept"),
    ):
        with engine.begin() as conn:
            with pytest.raises(IntegrityError) as error:
                _sql(conn, statement)
            assert _constraint(error.value) == constraint
    with engine.begin() as conn:
        _sql(conn, "UPDATE runtime_account_save_intent SET state='file_written'")
        _sql(
            conn,
            (
                "UPDATE runtime_account_save_intent SET "
                "state='confirmed',completed_at=now(),account_id='aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'"
            ),
        )
    with engine.begin() as conn:
        with pytest.raises(IntegrityError) as error:
            _sql(conn, "UPDATE runtime_account_save_intent SET state='intended',completed_at=NULL")
        assert _constraint(error.value) == "ck_runtime_account_save_intent_forward"


def test_import_marker_is_one_time(engine, seeded):
    with engine.begin() as conn:
        _sql(conn, ("INSERT INTO runtime_account_import (provider,account_id) VALUES ('openai','account')"))
    for statement, constraint in (
        ("INSERT INTO runtime_account_import (provider) VALUES ('openai')", "pk_runtime_account_import"),
        ("DELETE FROM runtime_account_import", "ck_runtime_account_import_immutable"),
    ):
        with engine.begin() as conn:
            with pytest.raises(IntegrityError) as error:
                _sql(conn, statement)
            assert _constraint(error.value) == constraint


def test_model_evidence_and_cli_defaults(engine, seeded):
    with engine.begin() as conn:
        _sql(conn, "INSERT INTO runtime_cli_settings (cli) VALUES ('claude'),('codex')")
        assert _sql(conn, "SELECT auto_switch,revision FROM runtime_cli_settings").all() == [
            (True, 1),
            (True, 1),
        ]
        _sql(conn, "INSERT INTO runtime_account_model (account_id,model) VALUES ('account','demo')")
        assert _sql(conn, "SELECT status,source,checked_at FROM runtime_account_model").one() == (
            "not_checked",
            None,
            None,
        )
    with engine.begin() as conn:
        with pytest.raises(IntegrityError) as error:
            _sql(conn, "UPDATE runtime_account_model SET status='available'")
        assert _constraint(error.value) == "ck_runtime_account_model_checked_pair"
    with engine.begin() as conn:
        _sql(conn, "UPDATE runtime_account_model SET status='available',source='fake_check',checked_at=now()")
        assert _sql(conn, "SELECT status FROM runtime_account_model").scalar() == "available"


def test_signin_terminal_clears_ciphertext_and_enforces_ttl(engine, seeded):
    with engine.begin() as conn:
        _sql(conn, _session("one"))
        _sql(
            conn,
            "UPDATE runtime_signin_session SET state='checking',revision=2,"
            "device_code='ABCD',target_account_id='aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',"
            "pasted_code_ciphertext=decode('0304','hex'),encryption_key_id='worker-demo'",
        )
    with engine.begin() as conn:
        with pytest.raises(IntegrityError) as error:
            _sql(conn, "UPDATE runtime_signin_session SET state='signed_in',revision=3")
        assert _constraint(error.value) == "ck_runtime_signin_session_ciphertext_cleared"
    with engine.begin() as conn:
        _sql(
            conn,
            "UPDATE runtime_signin_session SET state='signed_in',revision=3,"
            "device_code=NULL,pasted_code_ciphertext=NULL,encryption_key_id=NULL",
        )
        assert _sql(
            conn,
            "SELECT device_code,pasted_code_ciphertext,encryption_key_id FROM runtime_signin_session",
        ).one() == (None, None, None)
    with engine.begin() as conn:
        with pytest.raises(IntegrityError) as error:
            _sql(conn, _session("too-long").replace("15 minutes", "16 minutes"))
        assert _constraint(error.value) == "ck_runtime_signin_session_expiry"


def test_runtime_route_matches_attempt_and_cannot_be_rewritten(engine, seeded):
    project, _ = seeded
    with engine.begin() as conn:
        _sql(
            conn,
            "UPDATE attempt SET cli='codex',model='demo',account_id='account',account_epoch=1,"
            "route_reason='first_available',route_rule_version='v1'",
        )
        _sql(
            conn,
            "INSERT INTO runtime_profile (id,cli,cli_version,os,backend,binary_sha256) "
            "VALUES ('profile','codex','test','linux','test',:digest)",
            digest="a" * 64,
        )
        values = dict(
            project_id=project,
            attempt_id="attempt",
            profile_id="profile",
            account_id="account",
            account_epoch=1,
            container_name="test",
            cli="codex",
            model="demo",
            route_reason="first_available",
            route_rule_version="v1",
        )
        with pytest.raises(IntegrityError) as error:
            with conn.begin_nested():
                _add(conn, tables.runtime_attempt, **(values | {"model": "other"}))
        assert _constraint(error.value) == "ck_runtime_attempt_route_match"
        _add(conn, tables.runtime_attempt, **values)
    for statement, constraint in (
        ("UPDATE runtime_attempt SET model='other'", "ck_runtime_attempt_route_immutable"),
        ("DELETE FROM runtime_attempt", "ck_runtime_attempt_route_immutable"),
    ):
        with engine.begin() as conn:
            with pytest.raises(IntegrityError) as error:
                _sql(conn, statement)
            assert _constraint(error.value) == constraint


def test_request_route_rule_content_is_pinned(engine, seeded):
    with engine.begin() as conn:
        _sql(conn, "UPDATE request SET route_rule_version='v1',route_rules='{}'")
    for statement in (
        "UPDATE request SET route_rule_version='v2'",
        "UPDATE request SET route_rules='[]'",
        "UPDATE request SET route_rule_version=NULL,route_rules=NULL",
    ):
        with engine.begin() as conn:
            with pytest.raises(IntegrityError) as error:
                _sql(conn, statement)
            assert _constraint(error.value) == "ck_request_route_rule_immutable"


def test_k19_correction_columns_and_constraints(engine, seeded):
    project, request = seeded
    stage = next(iter(load_registry(Path(__file__).resolve().parents[3]).stages))
    with engine.begin() as conn:
        for version, cli in ((0, "codex"), (1, "claude")):
            _sql(
                conn,
                (
                    "INSERT INTO logical_step_account (project_id,request_id,plan_vers"
                    "ion,step_index,stage_id,pinned_cli) VALUES (:p,:r,:v,0,:s,:c)"
                ),
                p=project,
                r=request,
                v=version,
                s=stage,
                c=cli,
            )
        assert _sql(
            conn, "SELECT pinned_cli FROM logical_step_account ORDER BY plan_version"
        ).scalars().all() == ["codex", "claude"]
        _sql(conn, _session("correction"))
        _sql(conn, "UPDATE runtime_signin_session SET device_code='ABCD'")
    with engine.begin() as conn:
        with pytest.raises(IntegrityError) as error:
            _sql(conn, "UPDATE runtime_signin_session SET state='cancelled',revision=2")
        assert _constraint(error.value) == "ck_runtime_signin_session_ciphertext_cleared"


def test_correction_rejects_invalid_bindings_and_results(engine, seeded):
    with engine.begin() as conn:
        _sql(conn, _session("one"))
    for statement, constraint in (
        ("UPDATE runtime_signin_session SET device_code='bad'", "ck_runtime_signin_session_device_code"),
        (
            "UPDATE runtime_signin_session SET cli='claude',device_code='ABCD'",
            "ck_runtime_signin_session_binding",
        ),
        (
            "UPDATE runtime_signin_session SET target_account_id='bad'",
            "ck_runtime_signin_session_target_account",
        ),
        (
            "UPDATE runtime_signin_session SET state='checking',revision=2",
            "ck_runtime_signin_session_target_account",
        ),
        (
            "UPDATE runtime_signin_session SET account_id='account'",
            "ck_runtime_signin_session_target_account",
        ),
    ):
        with engine.begin() as conn:
            with pytest.raises(IntegrityError) as error:
                _sql(conn, statement)
            assert _constraint(error.value) == constraint
    with engine.begin() as conn:
        _sql(conn, "UPDATE runtime_signin_session SET target_account_id=:id", id="a" * 32)
    with engine.begin() as conn:
        with pytest.raises(IntegrityError) as error:
            _sql(conn, "UPDATE runtime_signin_session SET target_account_id=:id", id="b" * 32)
        assert _constraint(error.value) == "ck_runtime_signin_session_binding"


def test_check_draft_result_and_save_refusal(engine, seeded):
    with engine.begin() as conn:
        _sql(
            conn,
            (
                "INSERT INTO runtime_account_draft (id,owner_id,account_id,purpose"
                ",fingerprint,credential_version,form,state,result_code,checked_re"
                "vision,checked_fingerprint,result) VALUES ('check','account-owner"
                "','account','check','fp','v1','{}','checked','ok',1,'fp',CAST(:re"
                "sult AS jsonb))"
            ),
            result='{"lines": [], "models": []}',
        )
    for statement, constraint in (
        ("UPDATE runtime_account_draft SET result='[]'::jsonb", "ck_runtime_account_draft_result"),
        (
            "UPDATE runtime_account_draft SET result=jsonb_build_object('other',1)",
            "ck_runtime_account_draft_result",
        ),
        (
            "UPDATE runtime_account_draft SET result=jsonb_build_object('models',repeat('x',65536))",
            "ck_runtime_account_draft_result",
        ),
        (
            (
                "UPDATE runtime_account_draft SET credential_ciphertext=decode('01"
                "','hex'),encryption_key_id='worker'"
            ),
            "ck_runtime_account_draft_ciphertext_cleared",
        ),
        ("UPDATE runtime_account_draft SET purpose='save'", "ck_runtime_account_draft_binding"),
        ("UPDATE runtime_account_draft SET account_id=NULL", "ck_runtime_account_draft_binding"),
        (
            "UPDATE runtime_account_draft SET state='saving',revision=2,consumed_at=now()",
            "ck_runtime_account_draft_purpose_account",
        ),
        (
            (
                "INSERT INTO runtime_account_save_intent (id,draft_id,owner_id,dra"
                "ft_revision,draft_fingerprint,credential_version,target_account_i"
                "d) VALUES ('i','check','account-owner',1,'fp','v1','aaaaaaaaaaaaa"
                "aaaaaaaaaaaaaaaaaaa')"
            ),
            "ck_runtime_account_save_intent_check",
        ),
    ):
        with engine.begin() as conn:
            with pytest.raises(IntegrityError) as error:
                _sql(conn, statement)
            assert _constraint(error.value) == constraint


def test_save_intent_crash_target_and_immutability(engine, seeded):
    target = "b" * 32
    with engine.begin() as conn:
        _sql(
            conn,
            (
                "INSERT INTO runtime_account_draft (id,owner_id,fingerprint,creden"
                "tial_version,credential_ciphertext,encryption_key_id,form,state,r"
                "esult_code,checked_revision,checked_fingerprint) VALUES ('d','acc"
                "ount-owner','fp','v1',decode('01','hex'),'worker','{}','checked',"
                "'ok',1,'fp')"
            ),
        )
        _sql(
            conn,
            (
                "INSERT INTO runtime_account_save_intent (id,draft_id,owner_id,dra"
                "ft_revision,draft_fingerprint,credential_version,target_account_i"
                "d) VALUES ('i','d','account-owner',1,'fp','v1',:target)"
            ),
            target=target,
        )
        _sql(conn, "UPDATE runtime_account_save_intent SET state='file_written'")
        assert (
            _sql(
                conn,
                (
                    "SELECT target_account_id FROM runtime_account_save_intent WHERE s"
                    "tate='file_written' AND account_id IS NULL"
                ),
            ).scalar_one()
            == target
        )
        assert (
            _sql(conn, "SELECT count(*) FROM runtime_account WHERE id=:target", target=target).scalar_one()
            == 0
        )
    for statement, constraint in (
        (
            "UPDATE runtime_account_save_intent SET target_account_id='cccccccccccccccccccccccccccccccc'",
            "ck_runtime_account_save_intent_binding",
        ),
        (
            "UPDATE runtime_account_save_intent SET account_id='account'",
            "ck_runtime_account_save_intent_target_account",
        ),
    ):
        with engine.begin() as conn:
            with pytest.raises(IntegrityError) as error:
                _sql(conn, statement)
            assert _constraint(error.value) == constraint


def test_logical_step_identity_is_immutable(engine, seeded):
    project, request = seeded
    stage = next(iter(load_registry(Path(__file__).resolve().parents[3]).stages))
    with engine.begin() as conn:
        _add(
            conn,
            tables.logical_step_account,
            project_id=project,
            request_id=request,
            plan_version=1,
            step_index=0,
            stage_id=stage,
            pinned_cli="codex",
        )
    for statement in (
        "UPDATE logical_step_account SET plan_version=2",
        "UPDATE logical_step_account SET stage_id='different'",
        "UPDATE logical_step_account SET step_index=1",
    ):
        with engine.begin() as conn:
            with pytest.raises(IntegrityError) as error:
                _sql(conn, statement)
            assert _constraint(error.value) == "ck_logical_step_account_pinned"


def test_draft_purpose_and_secret_rules(engine, seeded):
    base = (
        "INSERT INTO runtime_account_draft "
        "(id,owner_id,fingerprint,credential_version,form,account_id,purpose,state,"
        "credential_ciphertext,encryption_key_id) "
        "VALUES ('d','account-owner','fp','v1','{}',:account,:purpose,:state,"
        "CASE WHEN :purpose='check' THEN decode('01','hex') END,"
        "CASE WHEN :purpose='check' THEN 'worker' END)"
    )
    for account, purpose, state, constraint in (
        (None, "check", "pending", "ck_runtime_account_draft_purpose_account"),
        (None, "save", "pending", "ck_runtime_account_draft_ciphertext_cleared"),
        ("account", "unknown", "pending", "ck_runtime_account_draft_purpose"),
    ):
        with engine.begin() as conn:
            with pytest.raises(IntegrityError) as error:
                _sql(conn, base, account=account, purpose=purpose, state=state)
            assert _constraint(error.value) == constraint
    with engine.begin() as conn:
        _sql(conn, base, account="account", purpose="models", state="pending")


def test_drop_subscription_token_upgrade_and_downgrade(engine):
    from uuid import uuid4

    from sqlalchemy import func
    from sqlalchemy.exc import DBAPIError

    with engine.begin() as conn:
        conn.execute(text("CREATE SCHEMA drop_token_test"))
        conn.execute(text("SET LOCAL search_path TO drop_token_test"))
        migrate(conn, "0025_github_token_draft")
        conn.execute(
            text(
                "INSERT INTO runtime_account (id,provider,label,status,kind) VALUES "
                "('old','anthropic','Old','active','setup_token'),"
                "('login','anthropic','Login','active','claude_login'),"
                "('key','anthropic','Key','active','api_key')"
            )
        )
        conn.execute(
            insert(tables.runtime_account).values(
                id="a" * 32,
                provider="anthropic",
                kind="api_key",
                label="Replacing",
                status="active",
            )
        )
        unchanged = (
            conn.execute(
                text("SELECT to_jsonb(a) FROM runtime_account a WHERE id IN ('login','key') ORDER BY id")
            )
            .scalars()
            .all()
        )
        unchanged = [
            {k: v for k, v in row.items() if k not in ("cheap_model", "strong_model")} for row in unchanged
        ]
        conn.execute(insert(tables.actor).values(id="owner", kind="owner", name="Owner"))
        ciphertext = uuid4().bytes
        conn.execute(
            insert(tables.runtime_account_draft).values(
                id="draft",
                owner_id="owner",
                fingerprint="checked",
                credential_version="1",
                credential_ciphertext=ciphertext,
                encryption_key_id="old-key",
                form={"provider": "anthropic", "kind": "setup_token", "label": "Old"},
                state="saving",
                checked_revision=1,
                checked_fingerprint="checked",
                result_code="ok",
                consumed_at=func.now(),
            )
        )
        conn.execute(
            insert(tables.runtime_account_save_intent).values(
                id="intent",
                draft_id="draft",
                owner_id="owner",
                draft_revision=1,
                draft_fingerprint="checked",
                target_account_id="a" * 32,
                credential_version="1",
            )
        )
        conn.execute(
            insert(tables.runtime_signin_session).values(
                id="session",
                owner_id="owner",
                cli="claude",
                label="Old",
                method="device",
                expires_at=func.now() + text("interval '10 minutes'"),
                pasted_code_ciphertext=ciphertext,
                encryption_key_id="old-key",
            )
        )
        migrate(conn)
        assert conn.execute(
            text("SELECT state,credential_ciphertext,encryption_key_id FROM runtime_account_draft")
        ).one() == ("failed", None, None)
        assert conn.execute(
            text("SELECT state,result_code,completed_at IS NOT NULL FROM runtime_account_save_intent")
        ).one() == ("failed", "signin_required", True)
        assert conn.execute(
            text("SELECT state,pasted_code_ciphertext,encryption_key_id FROM runtime_signin_session")
        ).one() == ("cancelled", None, None)
        assert (
            conn.execute(
                text("SELECT to_jsonb(a) FROM runtime_account a WHERE id IN ('login','key') ORDER BY id")
            )
            .scalars()
            .all()
            == unchanged
        )
        assert conn.scalar(text("SELECT count(*) FROM audit_log WHERE action='account.revoke'")) == 2
        assert conn.scalar(text("SELECT revision FROM runtime_account WHERE id='old'")) == 2
        rows = conn.execute(
            text("SELECT id,status,epoch,enabled,needs_signin_code FROM runtime_account ORDER BY id")
        ).all()
        assert rows == [
            ("a" * 32, "revoked", 2, False, "signin_required"),
            ("key", "active", 1, True, None),
            ("login", "active", 1, True, None),
            ("old", "revoked", 2, False, "signin_required"),
        ]
        with pytest.raises(DBAPIError, match="method"), conn.begin_nested():
            conn.execute(
                insert(tables.runtime_signin_session).values(
                    id="no-method",
                    owner_id="owner",
                    cli="claude",
                    label="Default",
                    state="cancelled",
                    expires_at=func.now() + text("interval '10 minutes'"),
                )
            )
        with pytest.raises(DBAPIError, match="ck_runtime_account_kind_provider"), conn.begin_nested():
            conn.execute(
                text(
                    "INSERT INTO runtime_account(id,provider,label,status,kind) "
                    "VALUES ('bad','anthropic','Bad','active','setup_token')"
                )
            )
        with pytest.raises(DBAPIError, match="setup_token_accounts_exist"), conn.begin_nested():
            command.downgrade(alembic_config(conn), "0025_github_token_draft")
        conn.execute(text("DELETE FROM runtime_account WHERE kind='setup_token'"))
        command.downgrade(alembic_config(conn), "0025_github_token_draft")
        conn.execute(
            text(
                "INSERT INTO runtime_account(id,provider,label,status,kind) "
                "VALUES ('allowed','anthropic','Allowed','active','setup_token')"
            )
        )
        conn.execute(text("SET LOCAL search_path TO public"))
        conn.execute(text("DROP SCHEMA drop_token_test CASCADE"))


def test_model_allowance_migration_preserves_statuses_and_current_choices(engine):
    with engine.begin() as conn:
        _sql(conn, "CREATE SCHEMA model_allowance_test")
        _sql(conn, "SET LOCAL search_path TO model_allowance_test")
        migrate(conn, "0027_base_refresh")
        _sql(
            conn,
            "INSERT INTO runtime_account (id,provider,label,status,kind) "
            "VALUES ('a','openai','A','active','api_key')",
        )
        _sql(
            conn,
            "INSERT INTO runtime_account_model (account_id,model,status,source,checked_at) VALUES "
            "('a','available','available','fake_check',now()),"
            "('a','refused','not_allowed','fake_check',now()),"
            "('a','unchecked','not_checked',NULL,NULL)",
        )
        from datetime import UTC, datetime
        from pathlib import Path
        from types import SimpleNamespace
        from typing import Literal, cast

        from aegisflow.orchestration.registry import read_yaml
        from aegisflow.orchestration.route_rules import RouteRules
        from aegisflow.orchestration.selector import Account, Facts, Step, load_facts, select_route

        rules = RouteRules.model_validate(read_yaml(Path.cwd(), "workflows/routes.yaml"))
        now = datetime(2026, 1, 1, tzinfo=UTC)
        defaults: dict[str, dict[str, str | None]] = {
            cli: {tier: "available" for tier in ("cheap", "strong")} for cli in ("claude", "codex")
        }
        old = Facts(
            accounts=(
                Account(
                    id="a",
                    cli="codex",
                    position=0,
                    epoch=1,
                    models=(
                        ("available", "available"),
                        ("refused", "not_allowed"),
                        ("unchecked", "not_checked"),
                    ),
                    allowed_models=("available",),
                ),
            )
        )

        def choices(facts):
            return tuple(
                select_route(
                    facts,
                    Step(),
                    rules,
                    SimpleNamespace(role=role),
                    cast(Literal["low", "med", "high"] | None, risk),
                    repair,
                    frozenset(("claude", "codex")),
                    frozenset(("claude", "codex")),
                    None,
                    defaults,
                    now,
                )
                for role in rules.roles
                for risk, repair in (("low", False), ("high", False), (None, True))
            )

        before = choices(old)
        migrate(conn, "0029_model_allowance")
        assert _sql(conn, "SELECT model,allowed FROM runtime_account_model ORDER BY model").all() == [
            ("available", True),
            ("refused", False),
            ("unchecked", False),
        ]
        migrate(conn, "head")
        assert choices(load_facts(conn, now)) == before
        command.downgrade(alembic_config(conn), "0027_base_refresh")
        assert _sql(conn, "SELECT model,status FROM runtime_account_model ORDER BY model").all() == [
            ("available", "available"),
            ("refused", "not_allowed"),
            ("unchecked", "not_checked"),
        ]
        _sql(conn, "DROP SCHEMA model_allowance_test CASCADE")
