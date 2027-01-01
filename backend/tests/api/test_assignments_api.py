"""Phân công owner: cùng selector, lệnh có revision và phát lại."""


# ruff: noqa: F811

from uuid import uuid4

import pytest
from sqlalchemy import event, func, select, text, update

from aegisflow.api.security import require_actor
from aegisflow.api.sessions import Actor
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from tests.orchestration.conftest import REGISTRY, run_seed  # noqa: F401
from tests.orchestration.test_claim_route import account, llm_seed, policy, profile  # noqa: F401

BASE = "/api/v1/assignments"


def rows(client):
    response = client.get(BASE)
    assert response.status_code == 200
    return response.json()


def find(client, role="planner", scope="role", level="", item=None):
    return next(
        r
        for r in rows(client)["rows"]
        if r["role"] == role
        and r["scope"] == scope
        and r["level"] == level
        and (item is None or r["item"] == item)
    )


def post(client, signed_in, path, body, etag, key=None):
    return client.post(
        BASE + path, json=body, headers=signed_in | {"If-Match": etag, "Idempotency-Key": key or uuid4().hex}
    )


def save(client, signed_in, row, choices, key=None):
    return post(
        client,
        signed_in,
        "/" + row["scope"] + "/" + row["item"],
        {"level": row["level"], "revision": row["revision"], "choices": choices},
        row["etag"],
        key,
    )


def test_empty_rows_and_named_contracts(client, signed_in, app):
    data = rows(client)
    registry = app.state.registry
    stages = [s for s in registry.stages.values() if s.kind == "llm"]
    assert len([r for r in data["rows"] if r["scope"] == "stage"]) == len(stages)
    assert len(data["automatic"]) == 4
    assert not data["sameModel"] and data["options"] == []
    assert all(r["revision"] == 0 and r["source"] == "automatic" and r["choices"] == [] for r in data["rows"])
    assert {r["level"] for r in data["rows"] if r["role"] == "developer" and r["scope"] == "role"} == {
        "normal",
        "hard",
    }
    assert {
        "AssignmentRow",
        "AutomaticModel",
        "AssignmentOption",
        "AssignmentsView",
        "AssignmentChoice",
        "AssignmentNow",
    } <= app.openapi()["components"]["schemas"].keys()


def test_save_replay_stale_delete_zero_revision_and_model_off(client, signed_in, engine):
    profile(engine, "claude")
    with engine.begin() as conn:
        identity = account(conn)
    row = find(client)
    choices = [{"accountId": identity, "model": "strong", "effort": "medium"}]
    key = uuid4().hex
    response = save(client, signed_in, row, choices, key)
    assert response.status_code == 200
    assert save(client, signed_in, row, choices, key).json() == response.json()
    assert save(client, signed_in, row, choices).status_code == 412
    current = find(client)
    assert current["source"] == "role" and current["choices"][0]["code"] is None
    assert current["choices"][0]["effort"] == "medium"
    assert current["now"]["model"] == "strong" and current["now"]["effort"] == "medium"
    assert current["now"]["account"]["id"] == identity
    stage = find(client, scope="stage")
    assert stage["source"] == "role" and stage["now"] == current["now"]
    result = client.post(
        f"/api/v1/accounts/{identity}/models/allow",
        json={"revision": 1, "model": "strong", "allowed": False},
        headers=signed_in
        | {
            "If-Match": etag_of(identity, 1),
            "Idempotency-Key": uuid4().hex,
        },
    )
    assert result.status_code == 200
    current = find(client)
    assert current["choices"][0]["code"] == "model_off"
    assert current["now"]["reason"] == "model_off" and current["now"]["model"] is None
    assert save(client, signed_in, current, []).status_code == 200
    deleted = find(client)
    assert deleted["source"] == "automatic" and deleted["revision"] == 0
    assert deleted["etag"] != row["etag"]
    assert save(client, signed_in, row, choices).status_code == 412
    with engine.connect() as conn:
        assert (
            len(conn.execute(select(t.audit_log).where(t.audit_log.c.action == "assignment.change")).all())
            == 2
        )


def test_effort_rejects_unknown_values_and_haiku_models(client, signed_in, engine):
    with engine.begin() as conn:
        identity = account(conn)
        conn.execute(
            t.runtime_account_model.insert().values(
                account_id=identity,
                model="claude-haiku-4-test",
                status="available",
                allowed=True,
                source="fake",
                checked_at=func.clock_timestamp(),
            )
        )
    row = find(client)
    unknown = save(client, signed_in, row, [{"accountId": identity, "model": "strong", "effort": "extreme"}])
    assert unknown.status_code == 422
    haiku = save(
        client, signed_in, row, [{"accountId": identity, "model": "claude-haiku-4-test", "effort": "low"}]
    )
    assert haiku.status_code == 422
    assert haiku.json()["reasons"] == ["effort_not_supported"]


def test_default_effort_keeps_legacy_json_shape(client, signed_in, engine):
    with engine.begin() as conn:
        identity = account(conn)
    row = find(client)
    response = save(client, signed_in, row, [{"accountId": identity, "model": "strong"}])
    assert response.status_code == 200
    with engine.connect() as conn:
        choices = conn.scalar(
            select(t.assignment.c.choices).where(
                t.assignment.c.scope == row["scope"],
                t.assignment.c.item == row["item"],
                t.assignment.c.level == row["level"],
            )
        )
    assert choices == [{"account_id": identity, "model": "strong"}]


@pytest.mark.parametrize(
    "case,code",
    [
        ("item", "unknown_item"),
        ("level", "unknown_level"),
        ("unknown", "unknown_account"),
        ("removed", "unknown_account"),
        ("off", "model_not_allowed"),
        ("unavailable", "model_not_allowed"),
        ("duplicate", "duplicate_choice"),
        ("many", "too_many_choices"),
        ("certified", "cli_not_certified"),
    ],
)
def test_refusals(client, signed_in, engine, monkeypatch, case, code):
    with engine.begin() as conn:
        identity = account(conn)
        if case == "removed":
            conn.execute(
                update(t.runtime_account)
                .where(t.runtime_account.c.id == identity)
                .values(status="revoked", revoked_at=func.clock_timestamp())
            )
        if case in ("off", "unavailable"):
            conn.execute(
                update(t.runtime_account_model)
                .where(t.runtime_account_model.c.account_id == identity)
                .values(**({"allowed": False} if case == "off" else {"status": "not_allowed"}))
            )
    row = find(client)
    choices = [{"accountId": "missing" if case == "unknown" else identity, "model": "strong"}]
    if case == "item":
        row = row | {"item": "missing"}
    if case == "level":
        row = row | {"level": "hard"}
    if case == "duplicate":
        choices *= 2
    if case == "many":
        choices *= 21
    if case == "certified":
        from aegisflow.execution import claude_build

        monkeypatch.setattr(claude_build, "CERTIFIED", frozenset())
    response = save(client, signed_in, row, choices)
    assert response.status_code == 422
    assert response.json()["reasons"] == [code]


def test_automatic_reset_and_removed_choice(client, signed_in, engine):
    with engine.begin() as conn:
        identity = account(conn)
    automatic = next(a for a in rows(client)["automatic"] if a["cli"] == "claude" and a["tier"] == "strong")
    path = "/automatic/claude/strong"
    body = {"revision": automatic["revision"], "model": "strong"}
    key = uuid4().hex
    response = post(client, signed_in, path, body, automatic["etag"], key)
    assert response.status_code == 200
    assert post(client, signed_in, path, body, automatic["etag"], key).json() == response.json()
    assert post(client, signed_in, path, body, automatic["etag"]).status_code == 412
    automatic = next(a for a in rows(client)["automatic"] if a["cli"] == "claude" and a["tier"] == "strong")
    assert automatic["model"] == "strong" and automatic["source"] == "owner" and automatic["accounts"] == 1
    assert (
        post(
            client,
            signed_in,
            path,
            {"revision": automatic["revision"], "model": "missing"},
            automatic["etag"],
        ).status_code
        == 422
    )
    assert (
        post(
            client, signed_in, path, {"revision": automatic["revision"], "model": None}, automatic["etag"]
        ).status_code
        == 200
    )
    row = find(client)
    assert save(client, signed_in, row, [{"accountId": identity, "model": "strong"}]).status_code == 200
    with engine.begin() as conn:
        conn.execute(
            update(t.runtime_account)
            .where(t.runtime_account.c.id == identity)
            .values(status="revoked", revoked_at=func.clock_timestamp())
        )
    row = find(client)
    assert row["choices"][0]["accountLabel"] is None and row["choices"][0]["code"] == "no_account"
    body = {"rows": [{k: row[k] for k in ("scope", "item", "level", "revision")}]}
    key = uuid4().hex
    etag = client.get(BASE).headers["etag"]
    result = post(client, signed_in, "/reset", body, etag, key)
    assert result.status_code == 200 and result.json()["value"]["removed"] == 1
    assert post(client, signed_in, "/reset", body, etag, key).json() == result.json()
    assert all(r["source"] == "automatic" for r in rows(client)["rows"])


@pytest.mark.parametrize(
    "method,path,body",
    [
        ("GET", "", None),
        ("POST", "/role/planner", {"revision": 0, "level": "", "choices": []}),
        ("POST", "/automatic/claude/strong", {"revision": 0, "model": None}),
        ("POST", "/reset", {"rows": []}),
    ],
)
def test_non_owner(client, signed_in, app, owner, method, path, body):
    app.dependency_overrides[require_actor] = lambda: Actor(id=owner, kind="manager")
    try:
        response = client.request(
            method, BASE + path, json=body, headers=signed_in | {"Idempotency-Key": uuid4().hex}
        )
        assert response.status_code == 404
    finally:
        app.dependency_overrides.clear()


def test_stage_precedence_claim_preview_and_runtime(client, signed_in, engine, app, llm_seed):
    from aegisflow.api.assignments import now_view
    from aegisflow.orchestration.claim_route import choose
    from aegisflow.orchestration.selector import load_facts

    profile(engine, "claude")
    _, request_id, run_id = llm_seed()
    with engine.begin() as conn:
        seeded_stage_id = conn.scalar(select(t.stage_run.c.stage_id).where(t.stage_run.c.id == run_id))
    assert seeded_stage_id is not None
    with engine.begin() as conn:
        identity = account(conn)
    row = find(client)
    assert save(client, signed_in, row, [{"accountId": identity, "model": "cheap"}]).status_code == 200
    stage = find(client, scope="stage", item=seeded_stage_id)
    assert stage["source"] == "role" and stage["now"]["model"] == "cheap"
    assert save(client, signed_in, stage, [{"accountId": identity, "model": "strong"}]).status_code == 200
    stage = find(client, scope="stage", item=seeded_stage_id)
    assert stage["source"] == "stage" and stage["now"]["model"] == "strong"
    with engine.begin() as conn:
        request = conn.execute(select(t.request).where(t.request.c.id == request_id)).one()
        run = conn.execute(select(t.stage_run).where(t.stage_run.c.id == run_id)).one()
        now = conn.scalar(select(func.clock_timestamp()))
        chosen, _ = choose(conn, REGISTRY, policy(), request, None, run, now)
        assert (
            now_view(chosen, {identity: "Fake"}, load_facts(conn, now)).model_dump(mode="json")
            == stage["now"]
        )
    app.state.settings = app.state.settings.model_copy(update={"execution": "claude"})
    role = next(r for r in client.get("/api/v1/runtime").json()["roles"] if r["role"] == "planner")
    assert role["choices"][0]["model"] == "cheap"
    assert save(client, signed_in, stage, []).status_code == 200
    assert find(client, scope="stage", item=seeded_stage_id)["now"]["model"] == "cheap"


def test_same_model_and_options(client, signed_in, engine):
    profile(engine, "claude")
    with engine.begin() as conn:
        identity = account(conn, enabled=False)
    data = rows(client)
    assert data["options"][0]["models"] == ["cheap", "strong"]
    assert data["automatic"][0]["accounts"] == 0
    for role, level in (("developer", "normal"), ("reviewer", "")):
        row = find(client, role=role, level=level)
        assert save(client, signed_in, row, [{"accountId": identity, "model": "cheap"}]).status_code == 200
    assert not rows(client)["sameModel"]
    with engine.begin() as conn:
        conn.execute(update(t.runtime_account).where(t.runtime_account.c.id == identity).values(enabled=True))
    assert rows(client)["sameModel"]


def test_preconditions_reset_is_atomic_and_conflicting_replay(client, signed_in, engine):
    with engine.begin() as conn:
        identity = account(conn)
    row = find(client)
    path = "/role/" + row["item"]
    body = {"revision": 0, "level": "", "choices": [{"accountId": identity, "model": "strong"}]}
    response = client.post(BASE + path, json=body, headers=signed_in | {"Idempotency-Key": uuid4().hex})
    assert response.status_code == 428
    key = uuid4().hex
    assert save(client, signed_in, row, body["choices"], key).status_code == 200
    assert save(client, signed_in, row, [], key).status_code == 409
    etag = client.get(BASE).headers["etag"]
    bad = {"rows": [{k: row[k] for k in ("scope", "item", "level", "revision")}]}
    assert post(client, signed_in, "/reset", bad, etag).status_code == 412
    assert find(client)["source"] == "role"
    assert post(client, signed_in, "/reset", {"rows": []}, etag).status_code == 409
    response = client.post(BASE + "/reset", json=bad, headers=signed_in | {"Idempotency-Key": uuid4().hex})
    assert response.status_code == 428


def test_roles_unavailable(client, signed_in, app, monkeypatch):
    from aegisflow.context import agent_versions
    from aegisflow.context.agent_bundle import AgentVersionError

    def fail(*args):
        raise AgentVersionError("snapshot_corrupt")

    app.state.agent_bundle = object()
    monkeypatch.setattr(agent_versions, "effective", fail)
    response = client.get(BASE)
    assert response.status_code == 503 and response.json()["code"] == "roles_unavailable"
    runtime = client.get("/api/v1/runtime").json()
    assert runtime["rolesProblem"] == "snapshot_corrupt"


def test_list_queries_are_batched_and_explained(client, signed_in, engine):
    queries = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("SELECT"):
            queries.append(statement)

    rows(client)
    event.listen(engine, "before_cursor_execute", capture)
    try:
        rows(client)
        count = len(queries)
        with engine.begin() as conn:
            for _ in range(4):
                account(conn)
        queries.clear()
        rows(client)
        assert len(queries) == count
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    with engine.connect() as conn:
        for table in ("assignment", "automatic_model", "runtime_account", "runtime_account_model"):
            plan = conn.scalar(text(f"EXPLAIN (ANALYZE, FORMAT JSON) SELECT * FROM {table}"))[0]
            assert "Actual Rows" in plan["Plan"]
            print(f"{table}: {plan['Plan']['Node Type']}; rows={plan['Plan']['Actual Rows']}")
        plan = conn.scalar(
            text(
                "EXPLAIN (ANALYZE, FORMAT JSON) SELECT entry.key, max(entry.value::bigint) FROM audit_log "
                "CROSS JOIN LATERAL jsonb_each_text(detail->'revisions') AS entry "
                "WHERE action IN ('assignment.change', 'assignment.automatic', 'assignment.reset') "
                "GROUP BY entry.key"
            )
        )[0]
        assert plan["Plan"]["Node Type"] == "Aggregate"
        print(f"assignment revisions: {plan['Plan']['Node Type']}; rows={plan['Plan']['Actual Rows']}")

        from aegisflow.ask_manager.provider import waiting_query
        from aegisflow.orchestration.selector import running_account_counts

        for name, query in (
            ("waiting accounts", waiting_query()),
            ("account slots", running_account_counts()),
        ):
            sql = str(query.compile(dialect=conn.dialect, compile_kwargs={"literal_binds": True}))
            plan = conn.scalar(text("EXPLAIN (ANALYZE, FORMAT JSON) " + sql))[0]
            assert "Actual Rows" in plan["Plan"]
            print(f"{name}: {plan['Plan']['Node Type']}; rows={plan['Plan']['Actual Rows']}")


def test_automatic_counts_permission_independent_of_availability(client, signed_in, engine):
    with engine.begin() as conn:
        identity = account(conn)
        conn.execute(
            update(t.runtime_account_model)
            .where(t.runtime_account_model.c.account_id == identity)
            .values(status="not_checked")
        )
    automatic = next(a for a in rows(client)["automatic"] if a["cli"] == "claude" and a["tier"] == "strong")
    path = "/automatic/claude/strong"
    response = post(
        client, signed_in, path, {"revision": automatic["revision"], "model": "strong"}, automatic["etag"]
    )
    assert response.status_code == 200
    automatic = next(a for a in rows(client)["automatic"] if a["cli"] == "claude" and a["tier"] == "strong")
    assert automatic["accounts"] == 1
    with engine.begin() as conn:
        conn.execute(
            update(t.runtime_account).where(t.runtime_account.c.id == identity).values(enabled=False)
        )
    assert (
        post(
            client, signed_in, path, {"revision": automatic["revision"], "model": "cheap"}, automatic["etag"]
        ).status_code
        == 422
    )


def test_reset_removes_orphaned_assignment(client, signed_in, engine, owner):
    with engine.begin() as conn:
        conn.execute(
            t.assignment.insert().values(
                scope="stage",
                item="retired-stage",
                level="",
                choices=[{"account_id": "retired", "model": "old"}],
                revision=1,
                changed_by=owner,
                changed_at=func.clock_timestamp(),
            )
        )
    response = client.get(BASE)
    assert all(row["item"] != "retired-stage" for row in response.json()["rows"])
    result = post(client, signed_in, "/reset", {"rows": []}, response.headers["etag"])
    assert result.status_code == 200
    assert result.json()["value"]["removed"] == 1


@pytest.mark.parametrize("item", ("ask", "report", "skill_search", "manager"))
def test_work_rows_can_be_assigned(client, signed_in, engine, item):
    profile(engine, "claude")
    with engine.begin() as conn:
        identity = account(conn)
    row = next(r for r in rows(client)["rows"] if r["scope"] == "work" and r["item"] == item)
    assert row["role"] == row["level"] == ""
    assert row["label"] == item
    assert save(client, signed_in, row, [{"accountId": identity, "model": "strong"}]).status_code == 200
    current = next(r for r in rows(client)["rows"] if r["scope"] == "work" and r["item"] == item)
    assert current["source"] == "work"
    assert current["now"]["model"] == "strong"


def test_stage_waiter_goes_before_work_and_cli_uses_account_slot(engine, llm_seed):
    from sqlalchemy import insert

    from aegisflow.ask_manager import provider
    from aegisflow.orchestration.selector import load_facts
    from tests.usage import NOW

    project, request, run = llm_seed()
    with engine.begin() as conn:
        identity = account(conn, kind="claude_login", max_parallel=1)
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == run).values(reason="busy"))
        conn.execute(
            insert(t.manager_decision).values(
                project_id=project,
                request_id=request,
                id="wait",
                stage_run_id=run,
                code="busy",
                cause="route",
                action="block",
                remaining_retries=0,
                after={"account_id": identity},
                at=NOW,
            )
        )
        assert provider.pick(conn, "cheap", {"claude": {"cheap": "cheap"}}, NOW) == provider.Unavailable(
            code="busy"
        )
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == run).values(reason=None))
    with engine.connect() as slot:
        slot.execute(select(func.pg_advisory_lock(70421005, func.hashtext(identity))))
        slot.commit()
        try:
            with engine.connect() as conn:
                assert load_facts(conn, NOW).accounts[0].running_count == 1
                assert provider.pick(
                    conn, "cheap", {"claude": {"cheap": "cheap"}}, NOW
                ) == provider.Unavailable(code="busy")
        finally:
            slot.execute(select(func.pg_advisory_unlock(70421005, func.hashtext(identity))))
            slot.commit()
    with engine.connect() as conn:
        assert isinstance(provider.pick(conn, "cheap", {"claude": {"cheap": "cheap"}}, NOW), provider.Picked)
