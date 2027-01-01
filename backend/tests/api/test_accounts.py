"""HTTP tài khoản: bí mật, revision và quyền owner qua PostgreSQL thật."""

# ruff: noqa: F811

import socket
from typing import Any
from uuid import uuid4

import pytest
from fastapi.routing import APIRoute
from sqlalchemy import func, insert, select, text, update

from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.runtime import account_check, accounts
from aegisflow.runtime.sealed_box import WorkerBox
from tests.orchestration.conftest import REGISTRY, run_seed  # noqa: F401
from tests.orchestration.test_claim_route import account, llm_seed, policy, profile  # noqa: F401
from tests.runtime.test_account_check import provider

BASE = "/api/v1/accounts"


def post(client, headers, path, body, **extra):
    return client.post(path, json=body, headers=headers | {"Idempotency-Key": uuid4().hex} | extra)


def form(**over):
    return (
        dict(
            provider="anthropic",
            kind="api_key",
            label="Local",
            models=("small", "large"),
            purpose="save",
        )
        | over
    )


def create(client, headers, **over):
    response = post(client, headers, BASE + "/drafts", form(credential="fake-" + uuid4().hex, **over))
    assert response.status_code == 201
    return response.json()["value"]


def check(engine, box, item, server, trust, model_defaults=()):
    assert account_check.run_check(
        engine,
        box,
        item["id"],
        "worker",
        trust=trust,
        model_defaults=model_defaults,
        resolver=lambda *_a, **_kw: socket.getaddrinfo(
            "127.0.0.1", server.server_port, type=socket.SOCK_STREAM
        ),
    )


def assert_no_secret(engine, marker, responses, caplog):
    assert all(marker not in r.text for r in responses)
    assert marker not in caplog.text
    with engine.connect() as conn:
        columns = conn.execute(
            text(
                "SELECT table_name, column_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND data_type IN "
                "('text', 'character varying', 'character', 'json', 'jsonb')"
            )
        ).all()
        assert any(table == "idempotency_record" for table, _column in columns)
        assert any(table == "procrastinate_jobs" for table, _column in columns)
        quote = conn.dialect.identifier_preparer.quote
        for table, column in columns:
            query = text(
                f"SELECT EXISTS (SELECT 1 FROM public.{quote(table)} "
                f"WHERE CAST({quote(column)} AS text) LIKE :marker)"
            )
            assert not conn.scalar(query, {"marker": "%" + marker + "%"})


@pytest.mark.parametrize("cli", ("anthropic", "openai"))
def test_draft_check_save_list_and_secret(engine, client, signed_in, settings, tmp_path, caplog, cli):
    marker = "fake-" + uuid4().hex
    box = WorkerBox(engine, settings.data_dir)
    responses = []
    with provider(tmp_path, "ok", marker) as (server, trust, _seen):
        body = form(
            provider=cli,
            credential=marker,
            customOrigin=f"https://provider.test:{server.server_port}",
            apiPath="/v1",
        )
        headers = signed_in | {"Idempotency-Key": uuid4().hex}
        response = client.post(BASE + "/drafts", json=body, headers=headers)
        responses.append(response)
        assert response.status_code == 201
        item = response.json()["value"]
        assert "credential" not in item["form"]
        responses.append(client.post(BASE + "/drafts", json=body, headers=headers))
        assert responses[-1].json() == response.json()
        assert_no_secret(engine, marker, responses, caplog)
        check(engine, box, item, server, trust)
        response = client.get(BASE + "/drafts/" + item["id"])
        responses.append(response)
        item = response.json()
        assert item["result"]["lines"] == ["address", "key", "models", "ok"]
        save_body = {"revision": item["revision"], "fingerprint": item["fingerprint"]}
        response = post(client, signed_in, BASE + "/drafts/" + item["id"] + "/save", save_body)
        responses.append(response)
        assert response.status_code == 200
        saving = client.get(BASE + "/drafts/" + item["id"]).json()
        assert saving["saveState"] == "saving" and saving["savedAccountId"] is None
        replay = post(client, signed_in, BASE + "/drafts/" + item["id"] + "/save", save_body)
        assert replay.json() == response.json()
        responses.append(replay)
        assert_no_secret(engine, marker, responses, caplog)
        with engine.connect() as conn:
            intent = conn.scalar(select(t.runtime_account_save_intent.c.id))
        assert accounts.process_save(engine, settings.data_dir, box, intent)
    response = client.get(BASE)
    responses.append(response)
    data = response.json()
    assert data["boxReady"]
    assert [c["cli"] for c in data["clis"]] == ["claude", "codex"]
    account = data["clis"][0 if cli == "anthropic" else 1]["accounts"][0]
    assert account["state"] == "active" and account["lastRunAt"] is None
    assert {m["status"] for m in account["models"]} == {"available"}
    saved = client.get(BASE + "/drafts/" + item["id"])
    responses.append(saved)
    assert saved.json()["saveState"] == "saved"
    assert saved.json()["savedAccountId"] == account["id"]
    credential_file = settings.data_dir / "runtime/accounts" / account["id"] / "token"
    assert credential_file.stat().st_mode & 0o777 == 0o600
    with engine.connect() as conn:
        audits = conn.execute(select(t.audit_log)).all()
        assert len(audits) == 3
        assert sum(row.actor_id is not None for row in audits) == 2
        assert sum(row.action == "account.save" and row.actor_id is None for row in audits) == 1
    removed = post(
        client,
        signed_in,
        BASE + "/" + account["id"] + "/remove",
        {"revision": account["revision"]},
        **{"If-Match": account["etag"]},
    )
    responses.append(removed)
    assert removed.status_code == 200
    assert credential_file.exists()
    assert accounts.sweep_revoked(engine, settings.data_dir) == 1
    assert not credential_file.exists()
    assert_no_secret(engine, marker, responses, caplog)


def test_empty_list(client, signed_in):
    response = client.get(BASE)
    assert response.status_code == 200
    assert response.json() == {
        "boxReady": False,
        "claudePasteEnabled": True,
        "clis": [
            {"cli": cli, "autoSwitch": True, "revision": 1, "etag": etag_of(cli, 1), "accounts": []}
            for cli in ("claude", "codex")
        ],
    }


@pytest.mark.parametrize("mode", ("key", "quota", "model_missing", "address"))
def test_check_failure_codes(engine, client, signed_in, settings, tmp_path, mode):
    marker = "fake-" + uuid4().hex
    box = WorkerBox(engine, settings.data_dir)
    with provider(tmp_path, mode, marker) as (server, trust, _):
        item = create(
            client, signed_in, customOrigin=f"https://provider.test:{server.server_port}", apiPath="/v1"
        )
        check(engine, box, item, server, trust)
    checked = client.get(BASE + "/drafts/" + item["id"]).json()
    assert checked["resultCode"] == mode
    response = post(
        client,
        signed_in,
        BASE + "/drafts/" + item["id"] + "/save",
        {"revision": checked["revision"], "fingerprint": checked["fingerprint"]},
    )
    assert response.status_code == 409 and response.json()["code"] == "check_invalid"


def test_replay_conflict_cancel_and_expiry(engine, client, signed_in, settings, monkeypatch):
    from datetime import datetime, timedelta

    WorkerBox(engine, settings.data_dir)
    headers = signed_in | {"Idempotency-Key": uuid4().hex}
    body = form(credential="fake-" + uuid4().hex)
    response = client.post(BASE + "/drafts", json=body, headers=headers)
    assert response.status_code == 201
    item = response.json()["value"]
    assert client.post(BASE + "/drafts", json=body | {"label": "changed"}, headers=headers).status_code == 409
    assert (
        client.post(
            BASE + "/drafts", json=body | {"credential": "fake-" + uuid4().hex}, headers=headers
        ).json()
        == response.json()
    )
    with engine.begin() as conn:
        claim = accounts.claim_draft(conn, item["id"], "worker")
        accounts.finish_check(conn, claim, "worker", "ok", {"lines": ["key"], "models": []})
    checked = client.get(BASE + "/drafts/" + item["id"]).json()
    save = {"revision": checked["revision"], "fingerprint": checked["fingerprint"]}
    changed = create(client, signed_in, label="Changed")
    with engine.begin() as conn:
        claim = accounts.claim_draft(conn, changed["id"], "worker")
        accounts.finish_check(conn, claim, "worker", "ok", {"lines": ["key"], "models": []})
    changed = client.get(BASE + "/drafts/" + changed["id"]).json()
    assert changed["fingerprint"] != checked["fingerprint"]
    rejected = post(
        client,
        signed_in,
        BASE + "/drafts/" + changed["id"] + "/save",
        {"revision": changed["revision"], "fingerprint": checked["fingerprint"]},
    )
    assert rejected.status_code == 409 and rejected.json()["code"] == "check_invalid"
    path = BASE + "/drafts/" + item["id"]
    assert post(client, signed_in, path + "/save", save | {"fingerprint": "changed"}).status_code == 409
    original = accounts.save_draft

    def expired(*args, **kwargs):
        return original(
            *args, **kwargs, now=datetime.fromisoformat(checked["expiresAt"]) + timedelta(seconds=1)
        )

    with monkeypatch.context() as patch:
        patch.setattr(accounts, "save_draft", expired)
        assert post(client, signed_in, path + "/save", save).status_code == 409
    fresh = create(client, signed_in)
    path = BASE + "/drafts/" + fresh["id"] + "/cancel"
    assert post(client, signed_in, path, {"revision": fresh["revision"]}).status_code == 200
    stale = post(client, signed_in, path, {"revision": fresh["revision"]})
    assert stale.status_code == 412 and stale.json()["current_revision"] == fresh["revision"] + 1
    assert stale.json()["reload_url"] == BASE
    assert client.get(BASE + "/drafts/missing").status_code == 404
    assert post(client, signed_in, BASE + "/drafts/missing/save", save).status_code == 404
    assert post(client, signed_in, BASE + "/drafts/missing/cancel", {"revision": 1}).status_code == 404


def test_validation_box_and_no_credential_fingerprint(
    engine, client, signed_in, settings, monkeypatch, caplog
):
    from aegisflow.api import accounts as api

    marker = "fake-" + uuid4().hex
    response = post(client, signed_in, BASE + "/drafts", form(credential=marker))
    assert response.status_code == 503 and response.json()["code"] == "box_unavailable"
    WorkerBox(engine, settings.data_dir)
    original = api.run_command
    seen = []

    def traced(ctx, operation, resource, body, *args, **kwargs):
        seen.append("credential" not in body.model_dump())
        return original(ctx, operation, resource, body, *args, **kwargs)

    monkeypatch.setattr(api, "run_command", traced)
    responses = [post(client, signed_in, BASE + "/drafts", form(credential=marker))]
    assert seen == [True]
    for over in (
        {"provider": marker},
        {"credential": {"invalid": marker}},
        {"customOrigin": "https://127.0.0.1", "apiPath": "/v1"},
    ):
        response = post(client, signed_in, BASE + "/drafts", form(credential=marker) | over)
        assert response.status_code == 422
        responses.append(response)
    assert_no_secret(engine, marker, responses, caplog)


def test_draft_owner_filter(engine, client, signed_in, settings):
    other = uuid4().hex
    WorkerBox(engine, settings.data_dir)
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id=other, name="Other", kind="owner"))
        item = accounts.create_draft(
            conn,
            other,
            accounts.AccountForm(provider="anthropic", kind="api_key", label="Other"),
            "fake-" + uuid4().hex,
        )
    path = BASE + "/drafts/" + item["id"]
    assert client.get(path).status_code == 404
    assert post(client, signed_in, path + "/cancel", {"revision": item["revision"]}).status_code == 404
    assert (
        post(
            client,
            signed_in,
            path + "/save",
            {"revision": item["revision"], "fingerprint": item["fingerprint"]},
        ).status_code
        == 404
    )


def routes():
    from aegisflow.api.accounts import router

    result = []
    for route in router.routes:
        assert isinstance(route, APIRoute)
        assert route.methods
        result.extend((method, route.path) for method in sorted(route.methods))
    return result


@pytest.mark.parametrize("method,path", routes())
@pytest.mark.parametrize("kind", ("manager", "signed-out"))
def test_every_route_denies_non_owner(client, signed_in, app, owner, method, path, kind):
    from aegisflow.api.security import require_actor
    from aegisflow.api.sessions import Actor

    path = (
        path.replace("{identity}", "missing")
        .replace("{cli}", "claude")
        .replace("{project_id}", "missing")
        .replace("{request_id}", "missing")
    )
    if kind == "signed-out":
        client.cookies.clear()
    else:
        app.dependency_overrides[require_actor] = lambda: Actor(id=owner, kind="manager")
    response = client.request(method, path, headers=signed_in, json={})
    assert response.status_code == (401 if kind == "signed-out" else 404)


@pytest.mark.parametrize("method,path", [r for r in routes() if r[0] == "POST"])
@pytest.mark.parametrize("bad", ("csrf", "origin"))
def test_every_write_security(client, signed_in, method, path, bad):
    headers = dict(signed_in)
    headers["X-CSRF-Token" if bad == "csrf" else "Origin"] = "invalid"
    response = client.request(method, path, json={}, headers=headers)
    assert response.status_code == 403


def test_account_commands_and_preconditions(engine, client, signed_in):
    from aegisflow.db.engine import etag_of
    from tests.orchestration.test_claim_route import account

    with engine.begin() as conn:
        first, second = account(conn), account(conn, position=1)
    listing = client.get(BASE).json()["clis"][0]
    path = BASE + "/" + first + "/enabled"
    assert post(client, signed_in, path, {"revision": 1, "enabled": False}).status_code == 428
    stale = post(client, signed_in, path, {"revision": 1, "enabled": False}, **{"If-Match": "stale"})
    assert stale.status_code == 412 and stale.json()["reload_url"] == BASE
    assert (
        post(
            client, signed_in, path, {"revision": 1, "enabled": False}, **{"If-Match": etag_of(first, 1)}
        ).status_code
        == 200
    )
    repeat = post(
        client, signed_in, path, {"revision": 1, "enabled": False}, **{"If-Match": etag_of(first, 1)}
    )
    assert repeat.status_code == 412 and repeat.json()["current_revision"] == 2
    assert client.get(BASE).json()["clis"][0]["accounts"][0]["state"] == "off"
    for order in (
        [],
        [{"id": first, "revision": 2}],
        [{"id": first, "revision": 2}, {"id": second, "revision": 1}, {"id": "missing", "revision": 1}],
    ):
        assert post(client, signed_in, BASE + "/order", {"cli": "claude", "order": order}).status_code == 412
    body = {"cli": "claude", "order": [{"id": second, "revision": 1}, {"id": first, "revision": 2}]}
    assert post(client, signed_in, BASE + "/order", body).status_code == 200
    assert [r["id"] for r in client.get(BASE).json()["clis"][0]["accounts"]] == [second, first]
    path = BASE + "/cli/claude"
    assert post(client, signed_in, path, {"revision": 1, "autoSwitch": False}).status_code == 428
    assert (
        post(
            client, signed_in, path, {"revision": 1, "autoSwitch": False}, **{"If-Match": listing["etag"]}
        ).status_code
        == 200
    )
    assert not client.get(BASE).json()["clis"][0]["autoSwitch"]
    assert (
        post(
            client, signed_in, path, {"revision": 1, "autoSwitch": True}, **{"If-Match": listing["etag"]}
        ).status_code
        == 412
    )
    path = BASE + "/" + first + "/remove"
    assert post(client, signed_in, path, {"revision": 3}).status_code == 428
    assert (
        post(client, signed_in, path, {"revision": 3}, **{"If-Match": etag_of(first, 3)}).status_code == 200
    )
    assert len(client.get(BASE).json()["clis"][0]["accounts"]) == 1
    with engine.connect() as conn:
        audits = conn.execute(select(t.audit_log)).all()
        assert len(audits) == 4 and all(row.actor_id is not None for row in audits)


def test_auto_switch_is_owner_only_and_audited(engine, client, signed_in, app, owner):
    from aegisflow.api.security import require_actor
    from aegisflow.api.sessions import Actor

    path = BASE + "/cli/claude"
    app.dependency_overrides[require_actor] = lambda: Actor(id=owner, kind="manager")
    denied = post(
        client,
        signed_in,
        path,
        {"revision": 1, "autoSwitch": False},
        **{"If-Match": etag_of("claude", 1)},
    )
    assert denied.status_code == 404
    app.dependency_overrides.clear()
    assert client.get(BASE).json()["clis"][0]["autoSwitch"] is True

    changed = post(
        client,
        signed_in,
        path,
        {"revision": 1, "autoSwitch": False},
        **{"If-Match": etag_of("claude", 1)},
    )
    assert changed.status_code == 200
    with engine.connect() as conn:
        audit = conn.execute(select(t.audit_log).where(t.audit_log.c.action == "account.auto_switch")).one()
    assert audit.actor_id == owner
    assert audit.detail == {"id": "claude", "revision": 1, "autoSwitch": False}


def join_owner(engine, owner, project):
    with engine.begin() as conn:
        conn.execute(insert(t.project_member).values(actor_id=owner, project_id=project))


def test_busy_remove_order_and_claim_race(engine, client, signed_in, owner, llm_seed):
    from concurrent.futures import ThreadPoolExecutor
    from datetime import UTC, datetime
    from threading import Barrier

    from aegisflow.orchestration.claim import Lease, claim

    profile(engine, "claude")
    first = llm_seed()
    with engine.begin() as conn:
        identity = account(conn)
        other = account(conn, position=1)
        lease = claim(conn, first[0], first[2], "worker", policy=policy())
        assert isinstance(lease, Lease)
    view = client.get(BASE).json()["clis"][0]["accounts"]
    assert next(r for r in view if r["id"] == identity)["busy"]
    path = BASE + "/" + identity + "/remove"
    response = post(client, signed_in, path, {"revision": 1}, **{"If-Match": etag_of(identity, 1)})
    assert response.status_code == 409 and response.json()["code"] == "account_busy"
    response = post(
        client,
        signed_in,
        BASE + "/order",
        {"cli": "claude", "order": [{"id": other, "revision": 1}, {"id": identity, "revision": 1}]},
    )
    assert response.status_code == 200
    with engine.begin() as conn:
        row = conn.execute(select(t.attempt).where(t.attempt.c.id == lease.attempt_id)).one()
        assert row.account_id == identity
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.id == lease.attempt_id)
            .values(ended_at=datetime.now(UTC), holds_write=False)
        )
        conn.execute(update(t.runtime_account).where(t.runtime_account.c.id == other).values(enabled=False))
    second = llm_seed()
    barrier = Barrier(2, timeout=10)

    def claim_one():
        with engine.begin() as conn:
            conn.exec_driver_sql("SET LOCAL lock_timeout = '8s'")
            barrier.wait()
            return claim(conn, second[0], second[2], "racer", policy=policy())

    def remove_one():
        barrier.wait()
        return post(client, signed_in, path, {"revision": 2}, **{"If-Match": etag_of(identity, 2)})

    with ThreadPoolExecutor(2) as pool:
        f, g = pool.submit(claim_one), pool.submit(remove_one)
        claimed, removed = f.result(timeout=15), g.result(timeout=15)
    assert removed.status_code in (200, 409)
    with engine.connect() as conn:
        revoked = (
            conn.scalar(select(t.runtime_account.c.status).where(t.runtime_account.c.id == identity))
            == "revoked"
        )
        attempts = conn.execute(select(t.attempt).where(t.attempt.c.request_id == second[1])).all()
    if removed.status_code == 200:
        assert revoked and not isinstance(claimed, Lease) and not attempts
    else:
        assert removed.json()["code"] == "account_busy"
        assert not revoked and isinstance(claimed, Lease)
        assert len(attempts) == 1 and attempts[0].account_id == identity


def test_try_now_all_results_and_two_clicks(engine, client, signed_in, owner, llm_seed):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import text

    from aegisflow.orchestration.claim import Lease, claim
    from aegisflow.orchestration.relay import defer_run
    from tests.orchestration.test_quota_wait import waiting

    profile(engine, "claude")
    seed = llm_seed()
    p, r, run = seed
    join_owner(engine, owner, p)
    path = f"/api/v1/projects/{p}/requests/{r}/try-now"
    response = client.post(path, headers=signed_in | {"Idempotency-Key": uuid4().hex})
    assert response.status_code == 422 and response.json()["reasons"] == ["not_waiting"]
    with engine.begin() as conn:
        conn.execute(update(t.request).where(t.request.c.id == r).values(status="paused"))
    response = post(client, signed_in, path, {})
    assert response.status_code == 422 and response.json()["reasons"] == ["not_live"]
    at = datetime.now(UTC)
    with engine.begin() as conn:
        identity = account(conn, quota_exhausted_at=at, next_try_at=at + timedelta(hours=1))
    waiting(engine, seed, at=at)
    with engine.begin() as conn:
        assert defer_run(conn, p, run, 1, not_before=at + timedelta(hours=1))
    for _ in range(2):
        response = post(client, signed_in, path, {})
        assert response.status_code == 200 and response.json()["value"] == {"result": "woken"}
    with engine.begin() as conn:
        jobs = conn.execute(text("SELECT scheduled_at FROM procrastinate_jobs WHERE status='todo'")).all()
        assert len(jobs) == 1 and jobs[0].scheduled_at is None
        assert conn.scalar(select(t.stage_run.c.not_before).where(t.stage_run.c.id == run)) is None
        probe = claim(conn, p, run, "probe", policy=policy())
        assert isinstance(probe, Lease)
    second = llm_seed()
    join_owner(engine, owner, second[0])
    waiting(engine, second, at=at)
    response = post(client, signed_in, f"/api/v1/projects/{second[0]}/requests/{second[1]}/try-now", {})
    assert response.status_code == 422 and response.json()["reasons"] == ["probe_running"]
    assert (
        post(client, signed_in, f"/api/v1/projects/{p}/requests/{second[1]}/try-now", {}).status_code == 404
    )
    assert post(client, signed_in, f"/api/v1/projects/{p}/requests/missing/try-now", {}).status_code == 404
    with engine.connect() as conn:
        assert (
            conn.scalar(
                select(t.runtime_account.c.probe_attempt_id).where(t.runtime_account.c.id == identity)
            )
            == probe.attempt_id
        )


def test_save_wakes_waiting_job_via_worker(engine, client, signed_in, owner, settings, tmp_path, llm_seed):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import text

    from aegisflow.orchestration.quota_wait import wake_ready
    from aegisflow.orchestration.relay import defer_run
    from tests.orchestration.test_quota_wait import waiting

    profile(engine, "claude")
    at = datetime.now(UTC)
    seed = llm_seed()
    with engine.begin() as conn:
        account(conn, quota_exhausted_at=at, next_try_at=at + timedelta(hours=1))
    waiting(engine, seed, at=at)
    with engine.begin() as conn:
        assert defer_run(conn, seed[0], seed[2], 1, not_before=at + timedelta(hours=1))
    assert wake_ready(engine, REGISTRY, policy()) == 0

    # Fixture chờ lấy model từ form vừa Check để dùng đúng bộ chọn của worker.
    marker = "fake-" + uuid4().hex
    box = WorkerBox(engine, settings.data_dir)
    with provider(tmp_path, "ok", marker) as (server, trust, _):
        item = create(
            client,
            signed_in,
            customOrigin=f"https://provider.test:{server.server_port}",
            apiPath="/v1",
            models=("cheap", "strong"),
        )
        check(engine, box, item, server, trust)
    checked = client.get(BASE + "/drafts/" + item["id"]).json()
    # Không dựng trạng thái Check giả; endpoint đã gọi cả hai model ở trên.
    response = post(
        client,
        signed_in,
        BASE + "/drafts/" + item["id"] + "/save",
        {"revision": checked["revision"], "fingerprint": checked["fingerprint"]},
    )
    assert response.status_code == 200
    with engine.connect() as conn:
        intent = conn.scalar(select(t.runtime_account_save_intent.c.id))
    assert accounts.process_save(engine, settings.data_dir, box, intent)

    assert wake_ready(engine, REGISTRY, policy()) == 1
    assert wake_ready(engine, REGISTRY, policy()) == 0
    with engine.connect() as conn:
        jobs = conn.execute(text("SELECT scheduled_at FROM procrastinate_jobs WHERE status='todo'")).all()
        assert len(jobs) == 1 and jobs[0].scheduled_at is None
        assert conn.scalar(select(t.stage_run.c.not_before).where(t.stage_run.c.id == seed[2])) is None
        assert conn.scalar(select(t.request.c.status).where(t.request.c.id == seed[1])) == "planning"


def test_list_state_precedence_and_constant_queries(engine, client, signed_in):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import event

    at = datetime.now(UTC)
    with engine.begin() as conn:
        identity = account(
            conn,
            enabled=False,
            needs_signin_at=at,
            needs_signin_code="auth",
            quota_exhausted_at=at,
            next_try_at=at + timedelta(hours=1),
            rate_limited_until=at + timedelta(minutes=1),
        )
    statements = []

    def capture(conn, cursor, statement, parameters, context, many):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append((statement, parameters))

    def get_state():
        with_queries = []
        event.listen(engine, "before_cursor_execute", capture)
        try:
            result = client.get(BASE)
            with_queries.extend(statements)
            statements.clear()
        finally:
            event.remove(engine, "before_cursor_execute", capture)
        assert result.status_code == 200
        view = next(r for r in result.json()["clis"][0]["accounts"] if r["id"] == identity)
        return view["state"], with_queries

    state, first_queries = get_state()
    assert state == "off"
    for values, expected in (
        ({"enabled": True}, "needs_signin"),
        ({"needs_signin_at": None, "needs_signin_code": None}, "quota"),
        ({"quota_exhausted_at": None, "next_try_at": None}, "rate_limited"),
        ({"rate_limited_until": None}, "active"),
    ):
        with engine.begin() as conn:
            conn.execute(update(t.runtime_account).where(t.runtime_account.c.id == identity).values(**values))
        assert get_state()[0] == expected
    with engine.begin() as conn:
        for position in range(1, 21):
            account(conn, position=position)
    _, queries = get_state()
    assert len(queries) == len(first_queries)
    list_queries = [
        (q, p)
        for q, p in queries
        if ("FROM runtime_account " in q or "FROM runtime_account_model" in q) and "pg_locks" not in q
    ]
    assert len(list_queries) == 2
    occupancy_queries = [(q, p) for q, p in queries if "pg_locks" in q]
    assert len(occupancy_queries) == 1
    with engine.connect() as conn:
        for query, parameters in list_queries:
            plan = conn.exec_driver_sql("EXPLAIN (ANALYZE, FORMAT JSON) " + query, parameters).scalar_one()[0]
            assert plan["Plan"]["Actual Rows"] >= 21
            assert plan["Execution Time"] >= 0
        query, parameters = occupancy_queries[0]
        plan = conn.exec_driver_sql("EXPLAIN (ANALYZE, FORMAT JSON) " + query, parameters).scalar_one()[0]
        assert plan["Execution Time"] >= 0


def test_check_existing_account_without_key(engine, client, signed_in, settings, tmp_path):
    marker = "fake-" + uuid4().hex
    box = WorkerBox(engine, settings.data_dir)
    with provider(tmp_path, "ok", marker) as (server, trust, _):
        body = form(
            credential=marker, customOrigin=f"https://provider.test:{server.server_port}", apiPath="/v1"
        )
        initial = post(client, signed_in, BASE + "/drafts", body).json()["value"]
        check(engine, box, initial, server, trust)
        checked = client.get(BASE + "/drafts/" + initial["id"]).json()
        saved = post(
            client,
            signed_in,
            BASE + "/drafts/" + initial["id"] + "/save",
            {"revision": checked["revision"], "fingerprint": checked["fingerprint"]},
        )
        assert saved.status_code == 200
        assert accounts.process_save(engine, settings.data_dir, box, saved.json()["value"]["intentId"])
        identity = client.get(BASE).json()["clis"][0]["accounts"][0]["id"]
        body.pop("credential")
        response = post(
            client, signed_in, BASE + "/drafts", body | {"purpose": "check", "accountId": identity}
        )
        assert response.status_code == 201
        item = response.json()["value"]
        check(engine, box, item, server, trust)
        assert client.get(BASE + "/drafts/" + item["id"]).json()["resultCode"] == "ok"
        changed = post(
            client,
            signed_in,
            BASE + "/drafts",
            body | {"purpose": "check", "accountId": identity, "customOrigin": "https://another.example"},
        )
        assert changed.status_code == 409 and changed.json()["code"] == "credential_changed"


@pytest.mark.parametrize(
    "suffix,body,status,code",
    (
        ("/cli/unknown", {"revision": 1, "autoSwitch": True}, 422, "cli_invalid"),
        ("/missing/enabled", {"revision": 1, "enabled": False}, 404, "not_found"),
        ("/missing/remove", {"revision": 1}, 404, "not_found"),
        ("/drafts", form(credential="", label="Valid"), 422, "key_invalid"),
        ("/drafts", form(label="  "), 422, "form_invalid"),
    ),
)
def test_error_mapping(client, signed_in, suffix, body, status, code):
    response = post(client, signed_in, BASE + suffix, body, **{"If-Match": "unknown"})
    assert response.status_code == status
    if status == 422:
        assert response.json()["reasons"] == [code]
    else:
        assert response.json()["code"] == code


def test_models_listing_commands_and_worker(engine, client, signed_in, settings, tmp_path, caplog):
    marker = "fake-" + uuid4().hex
    box = WorkerBox(engine, settings.data_dir)
    responses = []
    with provider(tmp_path, "ok", marker) as (server, trust, _):
        body = form(
            credential=marker, customOrigin=f"https://provider.test:{server.server_port}", apiPath="/v1"
        )
        initial = post(client, signed_in, BASE + "/drafts", body)
        assert initial.status_code == 201
        item = initial.json()["value"]
        check(engine, box, item, server, trust)
        item = client.get(BASE + "/drafts/" + item["id"]).json()
        saved = post(
            client,
            signed_in,
            BASE + "/drafts/" + item["id"] + "/save",
            {"revision": item["revision"], "fingerprint": item["fingerprint"]},
        )
        assert saved.status_code == 200
        assert accounts.process_save(engine, settings.data_dir, box, saved.json()["value"]["intentId"])
        account = client.get(BASE).json()["clis"][0]["accounts"][0]
        path = BASE + "/" + account["id"] + "/models"
        headers = signed_in | {"Idempotency-Key": uuid4().hex, "If-Match": account["etag"]}
        change = {"revision": account["revision"]}
        assert (
            client.post(path, json=change, headers=signed_in | {"Idempotency-Key": uuid4().hex}).status_code
            == 428
        )
        assert (
            client.post(
                path, json=change | {"revision": account["revision"] + 1}, headers=headers
            ).status_code
            == 412
        )
        response = client.post(path, json=change, headers=headers)
        responses.append(response)
        assert response.status_code == 201
        draft = response.json()["value"]
        assert draft["purpose"] == "models" and "cheapModel" not in draft["form"]
        assert "strongModel" not in draft["form"]
        assert client.post(path, json=change, headers=headers).json() == response.json()
        assert (
            client.post(path, json=change | {"strongModel": "different"}, headers=headers).status_code == 422
        )
        busy = post(
            client, signed_in, path, {"revision": account["revision"]}, **{"If-Match": account["etag"]}
        )
        assert busy.status_code == 409 and busy.json()["code"] == "account_busy"
        refused = post(client, signed_in, BASE + "/drafts", form(purpose="models", accountId=account["id"]))
        assert refused.status_code == 422 and "form_invalid" in refused.json()["reasons"]
        check(engine, box, draft, server, trust)
        finished = client.get(BASE + "/drafts/" + draft["id"])
        responses.append(finished)
        assert finished.json()["resultCode"] == "ok"
        account = client.get(BASE).json()["clis"][0]["accounts"][0]
        assert "strongModel" not in account
        assert any(
            m["model"] == "large" and m["status"] == "available" and m["source"] for m in account["models"]
        )
        refreshed = post(
            client,
            signed_in,
            path,
            {"revision": account["revision"]},
            **{"If-Match": account["etag"]},
        )
        responses.append(refreshed)
        assert refreshed.status_code == 201
        assert "cheapModel" not in refreshed.json()["value"]["form"]
        assert "strongModel" not in refreshed.json()["value"]["form"]
        check(
            engine,
            box,
            refreshed.json()["value"],
            server,
            trust,
            model_defaults=(("claude", "cheap", "default-small"),),
        )
        account = client.get(BASE).json()["clis"][0]["accounts"][0]
        assert "cheapModel" not in account and "strongModel" not in account
        refresh = post(
            client, signed_in, path, {"revision": account["revision"]}, **{"If-Match": account["etag"]}
        )
        assert refresh.status_code == 201
        refresh_draft = refresh.json()["value"]
        assert "cheapModel" not in refresh_draft["form"]
        assert "strongModel" not in refresh_draft["form"]
        with engine.begin() as conn:
            claim = accounts.claim_draft(conn, refresh_draft["id"], "worker")
        busy = post(
            client, signed_in, path, {"revision": account["revision"]}, **{"If-Match": account["etag"]}
        )
        assert busy.status_code == 409 and busy.json()["code"] == "account_busy"
        with engine.begin() as conn:
            conn.execute(
                update(t.runtime_account)
                .where(t.runtime_account.c.id == account["id"])
                .values(revision=account["revision"] + 1)
            )
            assert accounts.finish_check(conn, claim, "worker", "ok", {"lines": [], "models": []})
        changed = client.get(BASE + "/drafts/" + refresh_draft["id"])
        assert changed.json()["resultCode"] == "account_changed"
        with engine.connect() as conn:
            audits = conn.execute(select(t.audit_log).where(t.audit_log.c.action == "account.models")).all()
            assert len(audits) == 3
    assert_no_secret(engine, marker, [initial, saved, refresh, busy, changed, *responses], caplog)


def test_parallel_limit_revision_and_validation(engine, client, signed_in):
    with engine.begin() as conn:
        identity = account(conn)
    item = next(a for c in client.get(BASE).json()["clis"] for a in c["accounts"] if a["id"] == identity)
    assert (item["maxParallel"], item["runningCount"], item["busy"]) == (2, 0, False)
    path = BASE + f"/{identity}/parallel"
    body = {"revision": item["revision"], "maxParallel": 3}
    response = post(client, signed_in, path, body, **{"If-Match": item["etag"]})
    assert response.status_code == 200
    assert post(client, signed_in, path, body, **{"If-Match": item["etag"]}).status_code == 412
    for invalid in (0, 5, True, 1.5):
        assert post(client, signed_in, path, body | {"maxParallel": invalid}).status_code == 422
    item = next(a for c in client.get(BASE).json()["clis"] for a in c["accounts"] if a["id"] == identity)
    assert (item["maxParallel"], item["revision"]) == (3, body["revision"] + 1)


@pytest.mark.parametrize("account_id", (None, "existing"))
def test_create_and_replace_refuse_subscription_token(engine, client, signed_in, account_id):
    if account_id is not None:
        with engine.begin() as conn:
            conn.execute(
                insert(t.runtime_account).values(
                    id=account_id,
                    provider="anthropic",
                    kind="api_key",
                    label="Existing",
                    status="active",
                )
            )
    body = {
        "provider": "anthropic",
        "kind": "setup_token",
        "label": "Old",
        "accountId": account_id,
        "credential": "sk-ant-" + "oat01-" + uuid4().hex * 2,
    }
    response = post(client, signed_in, BASE + "/drafts", body)
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_request"
    if account_id is not None:
        with engine.connect() as conn:
            assert conn.execute(
                select(t.runtime_account.c.kind, t.runtime_account.c.epoch).where(
                    t.runtime_account.c.id == account_id
                )
            ).one() == ("api_key", 1)


def test_revoked_subscription_account_is_visible_as_needs_signin(engine, client, signed_in):
    from sqlalchemy import func

    identity = uuid4().hex
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_account).values(
                id=identity,
                provider="anthropic",
                kind="setup_token",
                label="Old",
                status="revoked",
                enabled=False,
                revoked_at=func.now(),
                needs_signin_at=func.now(),
                needs_signin_code="signin_required",
            )
        )
    response = client.get(BASE)
    assert response.status_code == 200
    account = next(a for group in response.json()["clis"] for a in group["accounts"] if a["id"] == identity)
    assert account["kind"] == "setup_token"
    assert account["state"] == "needs_signin"
    assert account["enabled"] is False


def test_model_allow_available_off_replay_and_validation(engine, client, signed_in):
    from datetime import UTC, datetime

    with engine.begin() as conn:
        identity = account(conn)
        conn.execute(
            insert(t.runtime_account_model).values(
                account_id=identity,
                model="choice",
                status="available",
                allowed=False,
                source="check",
                checked_at=datetime.now(UTC),
            )
        )
    item = next(a for c in client.get(BASE).json()["clis"] for a in c["accounts"] if a["id"] == identity)
    path = BASE + f"/{identity}/models/allow"
    body = {"model": "choice", "allowed": True, "revision": item["revision"]}
    headers = signed_in | {"Idempotency-Key": uuid4().hex, "If-Match": item["etag"]}
    first = client.post(path, json=body, headers=headers)
    assert first.status_code == 200
    assert client.post(path, json=body, headers=headers).json() == first.json()
    with engine.connect() as conn:
        assert (
            conn.scalar(
                select(t.runtime_account_model.c.allowed).where(
                    t.runtime_account_model.c.account_id == identity,
                    t.runtime_account_model.c.model == "choice",
                )
            )
            is True
        )
    assert post(client, signed_in, path, body, **{"If-Match": item["etag"]}).status_code == 412
    updated = next(a for c in client.get(BASE).json()["clis"] for a in c["accounts"] if a["id"] == identity)
    assert (
        post(
            client,
            signed_in,
            path,
            {"model": "choice", "allowed": False, "revision": updated["revision"]},
            **{"If-Match": updated["etag"]},
        ).status_code
        == 200
    )
    assert (
        post(
            client,
            signed_in,
            path,
            {"model": "x" * 201, "allowed": True, "revision": updated["revision"]},
            **{"If-Match": updated["etag"]},
        ).status_code
        == 422
    )


def test_allow_unknown_checks_only_requested_model(engine, client, signed_in, settings, tmp_path):
    marker = "fake-" + uuid4().hex
    box = WorkerBox(engine, settings.data_dir)
    with provider(tmp_path, "ok", marker) as (server, trust, seen):
        response = post(
            client,
            signed_in,
            BASE + "/drafts",
            form(
                credential=marker, customOrigin=f"https://provider.test:{server.server_port}", apiPath="/v1"
            ),
        )
        item = response.json()["value"]
        check(engine, box, item, server, trust)
        item = client.get(BASE + "/drafts/" + item["id"]).json()
        saved = post(
            client,
            signed_in,
            BASE + "/drafts/" + item["id"] + "/save",
            {"revision": item["revision"], "fingerprint": item["fingerprint"]},
        )
        assert accounts.process_save(engine, settings.data_dir, box, saved.json()["value"]["intentId"])
        account = client.get(BASE).json()["clis"][0]["accounts"][0]
        path = BASE + f"/{account['id']}/models/allow"
        body = {"revision": account["revision"], "model": "new-model", "allowed": True}
        headers = signed_in | {"If-Match": account["etag"], "Idempotency-Key": uuid4().hex}
        response = client.post(path, json=body, headers=headers)
        assert response.status_code == 200
        assert client.post(path, json=body, headers=headers).json() == response.json()
        assert client.post(path, json=body | {"model": "other"}, headers=headers).status_code == 409
        draft_id = response.json()["value"]["draftId"]
        refreshed = client.get(BASE).json()["clis"][0]["accounts"][0]
        assert refreshed["revision"] == account["revision"] + 1
        seen.clear()
        check(engine, box, {"id": draft_id}, server, trust)
        assert len(seen) == 1 and seen[0][1]["model"] == "new-model"
        with engine.connect() as conn:
            row = (
                conn.execute(
                    select(t.runtime_account_model).where(
                        t.runtime_account_model.c.account_id == account["id"],
                        t.runtime_account_model.c.model == "new-model",
                    )
                )
                .mappings()
                .one()
            )
            assert row["status"] == "available" and row["allowed"] is True


@pytest.mark.parametrize("mutation", ("changed", "removed", "refused"))
def test_allow_check_is_fenced_or_remains_off(
    engine, client, signed_in, settings, tmp_path, mutation, monkeypatch
):
    marker = "fake-" + uuid4().hex
    box = WorkerBox(engine, settings.data_dir)
    with provider(tmp_path, "ok", marker) as (server, trust, seen):
        response = post(
            client,
            signed_in,
            BASE + "/drafts",
            form(
                credential=marker, customOrigin=f"https://provider.test:{server.server_port}", apiPath="/v1"
            ),
        )
        draft = response.json()["value"]
        check(engine, box, draft, server, trust)
        draft = client.get(BASE + "/drafts/" + draft["id"]).json()
        saved = post(
            client,
            signed_in,
            BASE + "/drafts/" + draft["id"] + "/save",
            {"revision": draft["revision"], "fingerprint": draft["fingerprint"]},
        )
        assert accounts.process_save(engine, settings.data_dir, box, saved.json()["value"]["intentId"])
        item = client.get(BASE).json()["clis"][0]["accounts"][0]
        response = post(
            client,
            signed_in,
            BASE + f"/{item['id']}/models/allow",
            {"revision": item["revision"], "model": "new-model", "allowed": True},
            **{"If-Match": item["etag"]},
        )
        draft_id = response.json()["value"]["draftId"]
        if mutation == "refused":
            server.check_mode = "not_allowed_new"
        else:
            original = account_check._request

            def change_during_request(egress, method, path, payload=None):
                response = original(egress, method, path, payload)
                if method == "POST":
                    with engine.begin() as conn:
                        changes: dict[str, Any] = {"revision": t.runtime_account.c.revision + 1}
                        if mutation == "removed":
                            changes["status"] = "revoked"
                            changes["revoked_at"] = func.now()
                        conn.execute(
                            update(t.runtime_account)
                            .where(t.runtime_account.c.id == item["id"])
                            .values(**changes)
                        )
                return response

            monkeypatch.setattr(account_check, "_request", change_during_request)
        seen.clear()
        check(engine, box, {"id": draft_id}, server, trust)
        result = client.get(BASE + "/drafts/" + draft_id).json()
        assert result["resultCode"] == ("model_missing" if mutation == "refused" else "account_changed")
        if mutation == "refused":
            account_view = client.get(BASE).json()["clis"][0]["accounts"][0]
            displayed = next(model for model in account_view["models"] if model["model"] == "new-model")
            assert displayed["allowed"] is False and displayed["reasonCode"] == "model_missing"
        with engine.connect() as conn:
            assert (
                conn.scalar(
                    select(t.runtime_account_model.c.allowed).where(
                        t.runtime_account_model.c.account_id == item["id"],
                        t.runtime_account_model.c.model == "new-model",
                    )
                )
                is False
            )


def test_model_allow_rejects_manager_session(engine, client, settings, clock):
    import hashlib
    from datetime import UTC, datetime

    from aegisflow.api.sessions import COOKIE

    token, manager = uuid4().hex, uuid4().hex
    with engine.begin() as conn:
        identity = account(conn)
        conn.execute(insert(t.actor).values(id=manager, kind="manager", name="Manager"))
        conn.execute(
            insert(t.session).values(
                token_sha256=hashlib.sha256(token.encode()).hexdigest(),
                actor_id=manager,
                created_at=clock.now,
                last_seen_at=clock.now,
                expires_at=datetime(2027, 1, 1, tzinfo=UTC),
            )
        )
    client.cookies.set(COOKIE, token)
    csrf = client.get("/api/v1/session").json()["csrfToken"]
    response = post(
        client,
        {"Origin": settings.console_origin, "X-CSRF-Token": csrf},
        BASE + f"/{identity}/models/allow",
        {"revision": 1, "model": "demo", "allowed": True},
        **{"If-Match": etag_of(identity, 1)},
    )
    assert response.status_code == 404


def test_model_allow_rejects_secret_like_name_without_recording(engine, client, signed_in):
    with engine.begin() as conn:
        identity = account(conn)
    item = next(a for c in client.get(BASE).json()["clis"] for a in c["accounts"] if a["id"] == identity)
    name = "gh" + "p_" + "x" * 36
    response = post(
        client,
        signed_in,
        BASE + f"/{identity}/models/allow",
        {"revision": item["revision"], "model": name, "allowed": True},
        **{"If-Match": item["etag"]},
    )
    assert response.status_code == 422
    with engine.connect() as conn:
        assert not conn.scalar(
            select(t.runtime_account_model.c.model).where(t.runtime_account_model.c.model == name)
        )


@pytest.mark.parametrize(("purpose", "kind"), (("models", "list"), ("check", "check"), ("target", "check")))
def test_account_view_shows_active_model_job(engine, client, signed_in, settings, purpose, kind):
    WorkerBox(engine, settings.data_dir)
    with engine.begin() as conn:
        identity = account(conn)
        conn.execute(
            update(t.runtime_account)
            .where(t.runtime_account.c.id == identity)
            .values(kind="api_key", auth_style="x_api_key")
        )
        owner = conn.scalar(select(t.actor.c.id).where(t.actor.c.kind == "owner"))
        row = (
            conn.execute(select(t.runtime_account).where(t.runtime_account.c.id == identity)).mappings().one()
        )
        form = accounts.account_form(row)
        draft = accounts.create_draft(
            conn, owner, form, None, account_id=identity, purpose="models" if purpose == "target" else purpose
        )
        if purpose == "target":
            conn.execute(
                update(accounts.DRAFT)
                .where(accounts.DRAFT.c.id == draft["id"])
                .values(result={"lines": [], "models": [{"model": "new", "status": "not_checked"}]})
            )

    def view():
        return next(a for c in client.get(BASE).json()["clis"] for a in c["accounts"] if a["id"] == identity)

    assert view()["modelJob"] == {"kind": kind, "state": "pending"}
    with engine.begin() as conn:
        claim = accounts.claim_draft(conn, draft["id"], "worker")
    assert view()["modelJob"] == {"kind": kind, "state": "checking"}
    with engine.begin() as conn:
        assert accounts.finish_check(conn, claim, "worker", "ok", {"lines": [], "models": []})
    assert view()["modelJob"] is None


def test_account_check_and_listing_are_mutually_exclusive(engine, client, signed_in, settings):
    WorkerBox(engine, settings.data_dir)
    with engine.begin() as conn:
        identity = account(conn)
        conn.execute(
            update(t.runtime_account)
            .where(t.runtime_account.c.id == identity)
            .values(kind="api_key", auth_style="x_api_key")
        )
        owner = conn.scalar(select(t.actor.c.id).where(t.actor.c.kind == "owner"))
        row = (
            conn.execute(select(t.runtime_account).where(t.runtime_account.c.id == identity)).mappings().one()
        )
        form = accounts.account_form(row)
        draft = accounts.create_draft(conn, owner, form, None, account_id=identity, purpose="check")
    item = next(a for c in client.get(BASE).json()["clis"] for a in c["accounts"] if a["id"] == identity)
    response = post(
        client,
        signed_in,
        BASE + f"/{identity}/models",
        {"revision": item["revision"]},
        **{"If-Match": item["etag"]},
    )
    assert response.status_code == 409 and response.json()["code"] == "account_busy"
    with engine.begin() as conn:
        with pytest.raises(accounts.AccountError, match="account_busy"):
            accounts.create_draft(conn, owner, form, None, account_id=identity, purpose="models")
        accounts.cancel_draft(conn, owner, draft["id"], draft["revision"])
        accounts.create_draft(conn, owner, form, None, account_id=identity, purpose="models")
