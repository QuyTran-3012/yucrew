from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import insert, select, update

from aegisflow.ask_manager import ledger
from aegisflow.db import tables as t

URL = "/api/v1/ask-manager/calls"


@pytest.fixture
def calls(engine, owner, app, member_project):
    project = member_project("project")
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_account).values(
                id="account", provider="openai", label="Fake", status="active", kind="api_key"
            )
        )

    def create(name, pending=True, extra_projects=()):
        with engine.begin() as conn:
            ledger.hold(
                conn,
                call_id=name,
                question_id=name,
                actor_id=owner,
                number=1,
                generation=1,
                account_id="account",
                provider="openai",
                model="fake",
                tier="cheap",
                tokens=100,
                seconds=60,
                project_ids=(project, *extra_projects),
                sources=(),
                defaults=app.state.budget_policy,
            )
            if pending:
                assert ledger.sent(conn, name, 1)
                ledger.mark_unknown(conn, name)
        return project

    return create


@pytest.mark.parametrize("amount,expected", [(40, 40), (0, 0), (None, 100)])
def test_resolve_and_replay(client, signed_in, engine, calls, amount, expected):
    project = calls("one")
    headers = signed_in | {"Idempotency-Key": "resolve"}
    response = client.post(URL + "/one/resolve", json={"actualTokens": amount}, headers=headers)
    assert response.status_code == 200
    assert response.json()["value"]["spent"] == expected
    assert (
        client.post(URL + "/one/resolve", json={"actualTokens": amount}, headers=headers).json()
        == response.json()
    )
    assert client.post(URL + "/one/resolve", json={"actualTokens": 99}, headers=headers).status_code == 409
    with engine.connect() as conn:
        call = conn.execute(select(t.ask_call)).one()
        assert (call.status, call.spent_tokens) == ("settled", expected)
        funds = conn.execute(select(t.budget_fund)).all()
        assert {f.scope for f in funds} == {"global_day", "project_day", "ask_day", "ask_question"}
        assert all((f.spent_tokens, f.held_tokens) == (expected, 0) for f in funds)
        assert (
            len(conn.execute(select(t.audit_log).where(t.audit_log.c.action == "ask.budget_resolved")).all())
            == 1
        )
        assert conn.scalar(select(t.ask_call_project.c.project_id)) == project


def test_list_paging_and_missing_question(client, signed_in, calls):
    project = calls("one")
    calls("two", pending=False)
    first = client.get(URL, params={"limit": 1}).json()
    second = client.get(URL, params={"limit": 1, "cursor": first["nextCursor"]}).json()
    assert {first["items"][0]["id"], second["items"][0]["id"]} == {"one", "two"}
    assert second["nextCursor"] is None
    item = client.get(URL, params={"status": "pending"}).json()["items"][0]
    assert item["projectIds"] == [project] and item["kind"] is None and item["held"] == 100
    assert "text" not in str(item).lower()


def test_conflicts_and_owner(client, signed_in, owner, engine, calls):
    calls("held", pending=False)
    calls("pending")

    def post(name, key):
        return client.post(
            URL + f"/{name}/resolve",
            json={"actualTokens": None},
            headers=signed_in | {"Idempotency-Key": key},
        )

    assert post("missing", "missing").status_code == 404
    assert post("%00", "nul").status_code == 404
    assert post("held", "held").json()["code"] == "call_not_pending"
    assert post("pending", "first").status_code == 200
    assert post("pending", "second").json()["code"] == "call_not_pending"
    with engine.begin() as conn:
        conn.execute(update(t.actor).where(t.actor.c.id == owner).values(kind="manager"))
    with engine.connect() as conn:
        before = conn.execute(select(t.budget_fund)).all()
    response = client.get(URL)
    assert (response.status_code, response.json()["code"]) == (403, "owner_required")
    response = post("held", "manager")
    assert (response.status_code, response.json()["code"]) == (403, "owner_required")
    with engine.connect() as conn:
        assert conn.execute(select(t.budget_fund)).all() == before


def test_concurrent_resolution(client, signed_in, engine, calls):
    calls("race")
    barrier = Barrier(2, timeout=10)

    def settle(i):
        barrier.wait()
        return client.post(
            URL + "/race/resolve",
            json={"actualTokens": 30},
            headers=signed_in | {"Idempotency-Key": f"race-{i}"},
        ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(settle, (1, 2))) == [200, 409]
    with engine.connect() as conn:
        assert all((f.spent_tokens, f.held_tokens) == (30, 0) for f in conn.execute(select(t.budget_fund)))


def test_same_command_twice_at_once(client, signed_in, engine, calls):
    calls("twice")
    barrier = Barrier(2, timeout=10)

    def settle(_):
        barrier.wait()
        response = client.post(
            URL + "/twice/resolve", json={"actualTokens": 30}, headers=signed_in | {"Idempotency-Key": "same"}
        )
        return response.status_code, response.json()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(settle, (1, 2))
    assert first == second and first[0] == 200
    with engine.connect() as conn:
        assert all((f.spent_tokens, f.held_tokens) == (30, 0) for f in conn.execute(select(t.budget_fund)))


def test_incident_closes_and_cost_counts_once(client, signed_in, engine, calls, member_project):
    from datetime import timedelta

    from sqlalchemy import func

    from aegisflow.orchestration.health import sweep_incidents
    from aegisflow.orchestration.policy import EnginePolicy

    calls("incident", extra_projects=(member_project("other"),))
    with engine.begin() as conn:
        now = conn.scalar(select(func.clock_timestamp()))
        assert now is not None
        conn.execute(
            update(t.ask_call)
            .where(t.ask_call.c.id == "incident")
            .values(pending_since=now - timedelta(days=2))
        )
        sweep_incidents(conn, policy=EnginePolicy(), now=now)
        assert (
            conn.scalar(
                select(t.incident.c.id).where(
                    t.incident.c.subject == "ask:incident", t.incident.c.closed_at.is_(None)
                )
            )
            is not None
        )
    response = client.post(
        URL + "/incident/resolve",
        json={"actualTokens": 23},
        headers=signed_in | {"Idempotency-Key": "incident"},
    )
    assert response.status_code == 200
    with engine.begin() as conn:
        sweep_incidents(conn, policy=EnginePolicy(), now=now)
        assert (
            conn.scalar(select(t.incident.c.closed_at).where(t.incident.c.subject == "ask:incident"))
            is not None
        )
    total = client.get("/api/v1/usage/summary", params={"by": "model"}).json()["total"]
    assert total["calls"] == 1
    assert total["spent"] == 23


def test_deleted_question_still_resolves(client, signed_in, engine, owner, calls):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import delete

    calls("removed")
    with engine.begin() as conn:
        conn.execute(
            insert(t.ask_conversation).values(
                id="conversation",
                actor_id=owner,
                screen="manager",
                title="title",
                expires_at=datetime.now(UTC) + timedelta(days=1),
            )
        )
        conn.execute(
            insert(t.ask_question).values(
                id="removed",
                conversation_id="conversation",
                position=1,
                kind="chat",
                language="en",
                text="private question",
                state="queued",
            )
        )
    item = client.get(URL, params={"status": "pending"}).json()["items"][0]
    assert item["kind"] == "chat" and "private question" not in str(item)
    with engine.begin() as conn:
        conn.execute(delete(t.ask_question).where(t.ask_question.c.id == "removed"))
    assert client.get(URL).json()["items"][0]["kind"] is None
    assert (
        client.post(
            URL + "/removed/resolve",
            json={"actualTokens": None},
            headers=signed_in | {"Idempotency-Key": "deleted"},
        ).status_code
        == 200
    )


def test_invalid_amounts_and_missing_key(client, signed_in, calls):
    calls("validation")
    url = URL + "/validation/resolve"
    for value in (-1, 2**53, True, "1"):
        assert (
            client.post(
                url, json={"actualTokens": value}, headers=signed_in | {"Idempotency-Key": "invalid"}
            ).status_code
            == 422
        )
    assert client.post(url, json={"actualTokens": 1}, headers=signed_in).status_code == 422
