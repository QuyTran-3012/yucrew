import copy
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from fastapi.testclient import TestClient
from sqlalchemy import event, func, insert, select, text, update
from sqlalchemy.exc import IntegrityError

from aegisflow.api.security import require_actor
from aegisflow.api.sessions import Actor
from aegisflow.bootstrap.contracts import TemplateRegistry
from aegisflow.db import tables as t
from aegisflow.db.migrate import alembic_config
from tests.api.test_bootstrap import BODY, URL

TARGET = {"owner": "Example", "name": "demo", "visibility": "private", "branch": "main"}
OPERATIONS = ["create_repository", "create_seed"]


def choice():
    return copy.deepcopy(BODY) | {"target": TARGET.copy()}


def consent(client, headers):
    body = choice()
    shown = client.post(URL + "/targets", json=body, headers=headers)
    assert shown.status_code == 200
    return body | {"consentDigest": shown.json()["consentDigest"], "allowedOperations": OPERATIONS}


def counts(engine):
    with engine.connect() as conn:
        return tuple(
            conn.scalar(select(func.count()).select_from(table))
            for table in (t.bootstrap_intent, t.bootstrap_operation)
        )


def agree(client, headers, body, key="agree"):
    return client.post(URL + "/intents", json=body, headers=headers | {"Idempotency-Key": key})


def enable(app):
    app.state.settings = app.state.settings.model_copy(update={"bootstrap": "on"})


def test_targets_and_off_store_nothing(client, signed_in, engine):
    shown = client.post(URL + "/targets", json=choice(), headers=signed_in)
    assert shown.status_code == 200
    view = shown.json()
    assert view["target"] == TARGET
    assert view["seed"] == {"path": "README.md", "text": "# demo\n"}
    assert [op["code"] for op in view["operations"]] == OPERATIONS
    assert view["creation"] == "off"
    assert agree(client, signed_in, consent(client, signed_in)).json()["reasons"] == ["bootstrap_off"]
    assert counts(engine) == (0, 0)


@pytest.mark.parametrize("change", ["owner", "visibility", "branch", "version", "option", "operations"])
def test_changed_consent_stores_nothing(change, client, signed_in, app, engine):
    enable(app)
    body = consent(client, signed_in)
    if change in {"owner", "visibility", "branch"}:
        body["target"][change] = {"owner": "Another", "visibility": "public", "branch": "next"}[change]
    elif change == "option":
        body["options"]["description"] = "Changed description"
    elif change == "operations":
        body["allowedOperations"] = OPERATIONS[:1]
    else:
        original = app.state.templates.templates["next-web"]["1.0.1"]
        other = original.model_copy(update={"version": "1.0.2"})
        app.state.templates = TemplateRegistry(templates={"next-web": {"1.0.1": original, "1.0.2": other}})
        body["version"] = "1.0.2"
    response = agree(client, signed_in, body)
    assert response.json()["reasons"] == ["consent_changed"]
    assert counts(engine) == (0, 0)


def test_agreement_replay_conflict_audit_and_read(client, signed_in, app, engine, owner):
    enable(app)
    body = consent(client, signed_in)
    first = agree(client, signed_in, body)
    assert first.status_code == 200
    assert agree(client, signed_in, body).json() == first.json()
    changed = body | {"options": body["options"] | {"description": "another"}}
    assert agree(client, signed_in, changed).json()["code"] == "idempotency_conflict"
    identifier = first.json()["value"]["intentId"]
    detail = client.get(URL + "/intents/" + identifier).json()
    assert detail["status"] == "agreed"
    assert detail["target"] == TARGET
    assert detail["operations"] == [{"code": op, "status": None} for op in OPERATIONS]
    assert client.get(URL + "/intents/missing").status_code == 404
    assert counts(engine) == (1, 0)
    with engine.connect() as conn:
        row = conn.execute(select(t.bootstrap_intent)).one()
        assert row.actor_id == owner
        assert row.seed_path == "README.md" and row.seed_size == len(b"# demo\n")
        logs = conn.execute(select(t.audit_log).where(t.audit_log.c.action == "bootstrap_agreed")).all()
        assert len(logs) == 1
        assert logs[0].detail == {"intent_id": identifier, "preview_digest": row.preview_digest}


def test_mixed_case_target_taken(client, signed_in, app, engine):
    enable(app)
    body = consent(client, signed_in)
    assert agree(client, signed_in, body).status_code == 200
    other = choice() | {"target": TARGET | {"owner": "example", "name": "DEMO"}}
    digest = client.post(URL + "/targets", json=other, headers=signed_in).json()["consentDigest"]
    result = agree(
        client, signed_in, other | {"consentDigest": digest, "allowedOperations": OPERATIONS}, "second"
    )
    assert result.json()["reasons"] == ["target_taken"]
    assert counts(engine) == (1, 0)


def test_two_connections_agree_same_target_once(client, signed_in, app, engine, settings):
    enable(app)
    body = consent(client, signed_in)
    barrier = threading.Barrier(2, timeout=10)
    connections = set()

    def synchronize(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT INTO bootstrap_intent"):
            connections.add(id(conn.connection.driver_connection))
            barrier.wait()

    def submit(index):
        other = TestClient(app, base_url=settings.console_origin, cookies=client.cookies)
        try:
            return agree(other, signed_in, body, f"race-{index}")
        finally:
            other.close()

    event.listen(engine, "before_cursor_execute", synchronize)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(submit, range(2)))
    finally:
        event.remove(engine, "before_cursor_execute", synchronize)
    assert len(connections) == 2
    assert sorted(response.status_code for response in responses) == [200, 422]
    assert next(r for r in responses if r.status_code == 422).json()["reasons"] == ["target_taken"]
    assert counts(engine) == (1, 0)


def test_manager_refused_like_preview(client, signed_in, app, owner):
    app.dependency_overrides[require_actor] = lambda: Actor(id=owner, kind="manager")
    preview = client.post(URL + "/previews", json=BODY, headers=signed_in)
    targets = client.post(URL + "/targets", json=choice(), headers=signed_in)
    body = choice() | {"consentDigest": "a" * 64, "allowedOperations": OPERATIONS}
    refused = agree(client, signed_in, body)
    assert refused.status_code == targets.status_code == preview.status_code == 403
    assert refused.json()["code"] == targets.json()["code"] == preview.json()["code"]
    assert client.get(URL + "/intents/missing").status_code == 403


def test_withdrawn_and_invalid_target_no_value_echo(client, signed_in, app, engine):
    enable(app)
    for name in ["../bad", "bad\x01", 'bad"name', "repo.git", "a" * 101]:
        body = choice() | {"target": TARGET | {"name": name}}
        response = agree(
            client, signed_in, body | {"consentDigest": "a" * 64, "allowedOperations": OPERATIONS}
        )
        assert response.status_code == 422
        assert name not in response.text
    body = consent(client, signed_in)
    template = app.state.templates.templates["next-web"]["1.0.1"].model_copy(update={"status": "withdrawn"})
    app.state.templates = TemplateRegistry(templates={"next-web": {"1.0.1": template}})
    assert agree(client, signed_in, body).json()["code"] == "template_withdrawn"
    assert counts(engine) == (0, 0)


def test_database_guards_seed_and_immutable_agreement(client, signed_in, app, engine):
    enable(app)
    identifier = agree(client, signed_in, consent(client, signed_in)).json()["value"]["intentId"]
    operation = {"intent_id": identifier, "kind": "create_seed", "status": "intended", "receipt": None}
    with pytest.raises(IntegrityError):
        with engine.begin() as conn:
            conn.execute(insert(t.bootstrap_operation).values(operation))
    with engine.begin() as conn:
        conn.execute(insert(t.bootstrap_operation).values(operation | {"kind": "create_repository"}))
    with pytest.raises(IntegrityError):
        with engine.begin() as conn:
            conn.execute(insert(t.bootstrap_operation).values(operation))
    with engine.begin() as conn:
        conn.execute(
            update(t.bootstrap_operation)
            .where(t.bootstrap_operation.c.intent_id == identifier)
            .values(status="confirmed")
        )
        conn.execute(insert(t.bootstrap_operation).values(operation))
    with pytest.raises(IntegrityError):
        with engine.begin() as conn:
            conn.execute(
                update(t.bootstrap_intent).where(t.bootstrap_intent.c.id == identifier).values(name="changed")
            )
    with pytest.raises(IntegrityError):
        with engine.begin() as conn:
            conn.execute(
                update(t.bootstrap_operation)
                .where(t.bootstrap_operation.c.kind == "create_repository")
                .values(status="failed")
            )
    detail = client.get(URL + "/intents/" + identifier).json()
    assert {op["code"]: op["status"] for op in detail["operations"]} == {
        "create_repository": "confirmed",
        "create_seed": "intended",
    }


def test_bootstrap_migration_down_up_preserves_existing_data(engine, db, make_project):
    project = make_project("Migration survivor")
    with engine.begin() as conn:
        command.downgrade(alembic_config(conn), "0012_dependencies")
        assert conn.scalar(text("SELECT to_regclass('bootstrap_intent')")) is None
        command.upgrade(alembic_config(conn), "head")
        assert conn.scalar(select(t.project.c.name).where(t.project.c.id == project)) == "Migration survivor"
        latest = ScriptDirectory.from_config(alembic_config(conn)).get_current_head()
        assert conn.scalar(text("SELECT version_num FROM alembic_version")) == latest


def test_replay_survives_withdrawal_and_status_changes(client, signed_in, app, engine):
    enable(app)
    body = consent(client, signed_in)
    first = agree(client, signed_in, body)
    identifier = first.json()["value"]["intentId"]
    with engine.begin() as conn:
        conn.execute(
            update(t.bootstrap_intent).where(t.bootstrap_intent.c.id == identifier).values(status="active")
        )
    template = app.state.templates.templates["next-web"]["1.0.1"].model_copy(update={"status": "withdrawn"})
    app.state.templates = TemplateRegistry(templates={"next-web": {"1.0.1": template}})
    assert agree(client, signed_in, body).json() == first.json()
    assert agree(client, signed_in, body, "new-key").json()["code"] == "template_withdrawn"


def test_audit_failure_rolls_back_agreement(client, signed_in, app, engine):
    enable(app)
    body = consent(client, signed_in)

    def reject_audit(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT INTO audit_log"):
            raise RuntimeError("audit_unavailable")

    event.listen(engine, "before_cursor_execute", reject_audit)
    try:
        response = agree(client, signed_in, body)
        assert response.status_code == 500
        assert "audit_unavailable" not in response.text
    finally:
        event.remove(engine, "before_cursor_execute", reject_audit)
    assert counts(engine) == (0, 0)


def test_done_reserves_target_and_stopped_releases_it(client, signed_in, app, engine):
    enable(app)
    body = consent(client, signed_in)
    identifier = agree(client, signed_in, body).json()["value"]["intentId"]
    with engine.begin() as conn:
        conn.execute(
            update(t.bootstrap_intent).where(t.bootstrap_intent.c.id == identifier).values(status="done")
        )
    assert agree(client, signed_in, body, "while-done").json()["reasons"] == ["target_taken"]
    with engine.begin() as conn:
        conn.execute(
            update(t.bootstrap_intent)
            .where(t.bootstrap_intent.c.id == identifier)
            .values(status="stopped", stop_code="cancelled")
        )
    assert agree(client, signed_in, body, "after-stop").status_code == 200
    assert client.get(URL + "/intents/" + identifier).json()["stopCode"] == "cancelled"
    assert counts(engine) == (2, 0)


def test_intent_receipts_use_saved_target_not_remote_url(client, signed_in, app, engine):
    enable(app)
    identifier = agree(client, signed_in, consent(client, signed_in)).json()["value"]["intentId"]
    before = client.get(URL + "/intents/" + identifier).json()
    assert before["repositoryUrl"] is None and before["seedCommit"] is None
    with engine.begin() as conn:
        conn.execute(
            insert(t.bootstrap_operation).values(
                intent_id=identifier,
                kind=OPERATIONS[0],
                status="confirmed",
                receipt={
                    "repository_id": 123,
                    "full_name": "foreign/name",
                    "url": "https://invalid.example/foreign",
                },
            )
        )
        conn.execute(
            insert(t.bootstrap_operation).values(
                intent_id=identifier, kind=OPERATIONS[1], status="confirmed", receipt={"commit_sha": "a" * 40}
            )
        )
    after = client.get(URL + "/intents/" + identifier).json()
    assert after["repositoryUrl"] == "https://github.com/Example/demo"
    assert after["seedCommit"] == "a" * 40
    assert "invalid.example" not in str(after)
