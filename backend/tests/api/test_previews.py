import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text, update

from aegisflow.db import tables as t


@pytest.fixture
def preview_gate(engine, member_project, seed_gate, add_artifact, bind_repository):
    project = member_project("preview")
    bind_repository(project)
    gate = seed_gate(project, kind="design", workflow="feature", head_sha="b" * 40)
    add_artifact(gate, "prototype", {"mode": "static_html", "patch_sha256": "c" * 64})
    add_artifact(gate, "design_check", {"passed": True}, sha256=gate.digest, head_sha="b" * 40)
    return gate


@pytest.fixture
def previews_enabled(app, monkeypatch):
    from aegisflow.api import previews

    app.state.settings = app.state.settings.model_copy(
        update={"preview_install_id": "test-previews", "execution": "claude"}
    )
    monkeypatch.setattr(previews, "load_ui", lambda *a: object())


def url(gate):
    return f"/api/v1/projects/{gate.project_id}/requests/{gate.request_id}/previews"


def test_token_once_not_persisted_and_close(
    client, signed_in, preview_gate, previews_enabled, engine, caplog
):
    gate = preview_gate
    headers = signed_in | {"Idempotency-Key": uuid4().hex}
    opened = client.post(url(gate), headers=headers)
    assert opened.status_code == 200
    value = opened.json()["value"]
    token = value["token"]
    assert isinstance(token, str) and token
    replay = client.post(url(gate), headers=headers)
    assert replay.json()["value"] == value | {"token": None}
    current = client.get(url(gate) + "/current")
    assert current.json()["mode"] == "static_html"
    assert "token" not in current.json()
    with engine.connect() as conn:
        row = conn.execute(select(t.preview)).one()
        assert row.token_digest == hashlib.sha256(token.encode()).hexdigest()
        for table in (t.preview, t.event, t.idempotency_record):
            data = [dict(r._mapping) for r in conn.execute(select(table))]
            assert token not in json.dumps(data, default=str)
    assert token not in caplog.text
    closed = client.delete(
        url(gate) + "/" + value["id"],
        headers=signed_in | {"Idempotency-Key": uuid4().hex, "If-Match": current.headers["etag"]},
    )
    assert closed.status_code == 200
    assert client.get(url(gate) + "/current").json()["status"] == "closed"


def test_parallel_opens_one_preview(engine, preview_gate):
    from aegisflow.api.previews import request_preview

    barrier = Barrier(2, timeout=10)

    def open_one():
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '8s'"))
            barrier.wait()
            return request_preview(
                conn, preview_gate.project_id, preview_gate.request_id, install_id="test-previews"
            )

    with ThreadPoolExecutor(2) as pool:
        results = tuple(pool.map(lambda _: open_one(), range(2)))
    assert len({result.id for result in results}) == 1
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.preview)) == 1


def test_disabled_and_foreign_project(client, signed_in, preview_gate, make_project):
    assert client.post(url(preview_gate), headers=signed_in | {"Idempotency-Key": uuid4().hex}).json()[
        "reasons"
    ] == ["preview_disabled"]
    foreign = make_project("foreign")
    path = url(preview_gate).replace(preview_gate.project_id, foreign)
    assert client.get(path + "/current").status_code == 404
    assert client.post(path, headers=signed_in | {"Idempotency-Key": uuid4().hex}).status_code == 404


def test_current_get_has_no_writes(client, signed_in, preview_gate, previews_enabled, engine):
    response = client.post(url(preview_gate), headers=signed_in | {"Idempotency-Key": uuid4().hex})
    with engine.begin() as conn:
        conn.execute(
            update(t.gate)
            .where(t.gate.c.gate_run_id == preview_gate.gate_run_id)
            .values(closed_at=func.now(), closed_reason="superseded")
        )
    assert client.get(url(preview_gate) + "/current").json()["reason"] == "not_allowed"
    with engine.connect() as conn:
        assert (
            conn.scalar(select(t.preview.c.status).where(t.preview.c.id == response.json()["value"]["id"]))
            == "requested"
        )


def test_installation_limit_serializes_distinct_gates(engine, preview_gate, seed_gate, add_artifact):
    from aegisflow.api.previews import request_preview
    from aegisflow.design.errors import DesignRejected

    gates = [preview_gate]
    for _ in range(2):
        gate = seed_gate(preview_gate.project_id, kind="design", workflow="feature", head_sha="b" * 40)
        add_artifact(gate, "prototype", {"mode": "route"})
        add_artifact(gate, "design_check", {"passed": True}, sha256=gate.digest, head_sha="b" * 40)
        gates.append(gate)
    with engine.begin() as conn:
        request_preview(conn, gates[0].project_id, gates[0].request_id, install_id="test-previews")
    barrier = Barrier(2, timeout=10)

    def open_one(gate):
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '8s'"))
            barrier.wait()
            try:
                return request_preview(conn, gate.project_id, gate.request_id, install_id="test-previews")
            except DesignRejected as error:
                assert error.code == "preview_limit"
                return None

    with ThreadPoolExecutor(2) as pool:
        results = tuple(pool.map(open_one, gates[1:]))
    assert sum(value is not None for value in results) == 1
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.preview)) == 2


def test_preview_identity_and_forward_status_constraints(engine, preview_gate):
    from sqlalchemy import delete, insert
    from sqlalchemy.exc import DBAPIError

    from aegisflow.api.previews import request_preview

    with engine.begin() as conn:
        grant = request_preview(
            conn, preview_gate.project_id, preview_gate.request_id, install_id="test-previews"
        )
        original = dict(conn.execute(select(t.preview)).one()._mapping)
        for mutation in (
            update(t.preview).values(commit_sha="c" * 40),
            update(t.preview).values(status="ready"),
            update(t.preview).values(status="building", reason="invalid"),
            update(t.preview).values(status="building", closed_at=func.clock_timestamp()),
            delete(t.preview),
        ):
            with pytest.raises(DBAPIError), conn.begin_nested():
                conn.execute(mutation)
        with pytest.raises(DBAPIError), conn.begin_nested():
            conn.execute(insert(t.preview).values(original | {"id": "z" * 16}))
        for column, invalid in [
            ("id", "bad"),
            ("target", "unknown"),
            ("token_digest", "bad"),
            ("gate_revision", 0),
            ("expires_at", original["created_at"]),
        ]:
            with pytest.raises(DBAPIError), conn.begin_nested():
                conn.execute(
                    insert(t.preview).values(
                        original
                        | {
                            "id": "y" * 16,
                            "status": "closed",
                            "closed_at": original["created_at"],
                            "reason": "test",
                            column: invalid,
                        }
                    )
                )
        for status in ("building", "ready", "closed"):
            values = {"status": status}
            if status == "closed":
                values |= {"reason": "owner_closed", "closed_at": func.now()}
            conn.execute(update(t.preview).where(t.preview.c.id == grant.id).values(**values))
        with pytest.raises(DBAPIError), conn.begin_nested():
            conn.execute(update(t.preview).values(status="building", reason=None, closed_at=None))


def test_preview_migration_roundtrip_on_test_database(engine, db, make_project):
    from alembic import command

    from aegisflow.db.migrate import alembic_config, migrate

    project = make_project("preserved")
    with engine.begin() as conn:
        command.downgrade(alembic_config(conn), "0009_design_thread")
        assert conn.scalar(text("SELECT to_regclass('preview')")) is None
        assert conn.scalar(select(t.project.c.id)) == project
        migrate(conn)
        assert conn.scalar(text("SELECT to_regclass('preview')")) == "preview"


def test_preview_never_creates_evidence_or_decisions(
    client, signed_in, preview_gate, previews_enabled, engine
):
    def snapshot():
        with engine.connect() as conn:
            return tuple(
                tuple(conn.execute(select(table)).all())
                for table in (t.gate, t.approval, t.artifact, t.ui_baseline)
            )

    before = snapshot()
    opened = client.post(url(preview_gate), headers=signed_in | {"Idempotency-Key": uuid4().hex})
    assert opened.status_code == 200
    assert snapshot() == before


def test_current_query_explain_analyze(engine, preview_gate):
    from aegisflow.api.previews import request_preview

    with engine.begin() as conn:
        request_preview(conn, preview_gate.project_id, preview_gate.request_id, install_id="test-previews")
        query = (
            select(t.preview)
            .where(
                t.preview.c.project_id == preview_gate.project_id,
                t.preview.c.request_id == preview_gate.request_id,
            )
            .order_by(t.preview.c.created_at.desc(), t.preview.c.id.desc())
            .limit(1)
        )
        plan = conn.scalar(
            text(
                "EXPLAIN (ANALYZE, FORMAT JSON) "
                + str(query.compile(conn, compile_kwargs={"literal_binds": True}))
            )
        )
        assert plan[0]["Plan"]["Actual Rows"] == 1
        assert plan[0]["Plan"]["Node Type"] == "Limit"


def test_no_ui_configuration_disables_preview(client, signed_in, preview_gate, previews_enabled, monkeypatch):
    from aegisflow.api import previews

    monkeypatch.setattr(previews, "load_ui", lambda *a: None)
    assert client.get(url(preview_gate) + "/current").json()["reason"] == "preview_disabled"
    assert client.post(url(preview_gate), headers=signed_in | {"Idempotency-Key": uuid4().hex}).json()[
        "reasons"
    ] == ["preview_disabled"]


def test_non_owner_and_foreign_close_do_not_reveal_preview(
    client, signed_in, preview_gate, previews_enabled, engine, owner, make_project
):
    opened = client.post(url(preview_gate), headers=signed_in | {"Idempotency-Key": uuid4().hex})
    identifier = opened.json()["value"]["id"]
    foreign = make_project("foreign")
    assert (
        client.delete(
            url(preview_gate).replace(preview_gate.project_id, foreign) + "/" + identifier,
            headers=signed_in | {"Idempotency-Key": uuid4().hex},
        ).status_code
        == 404
    )
    with engine.begin() as conn:
        conn.execute(update(t.actor).where(t.actor.c.id == owner).values(kind="manager"))
    assert client.get(url(preview_gate) + "/current").status_code == 404
    assert (
        client.post(url(preview_gate), headers=signed_in | {"Idempotency-Key": uuid4().hex}).status_code
        == 403
    )


def test_owner_preview_switch_applies_without_restart(client, signed_in, preview_gate, previews_enabled):
    switch = "/api/v1/settings/previews"
    etag = client.get(switch).headers["etag"]
    changed = client.post(
        switch,
        json={"value": "off", "revision": 0},
        headers=signed_in | {"Idempotency-Key": "disable-previews", "If-Match": etag},
    )
    assert changed.status_code == 200
    assert client.get(url(preview_gate) + "/current").json()["reason"] == "preview_disabled"
    assert client.post(url(preview_gate), headers=signed_in | {"Idempotency-Key": "preview-disabled"}).json()[
        "reasons"
    ] == ["preview_disabled"]
