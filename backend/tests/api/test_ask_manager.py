from uuid import uuid4

import pytest
from sqlalchemy import select

from aegisflow.db import tables as t
from tests.ask_manager.test_ledger import chat as chat

BASE = "/api/v1/ask-manager"


def test_conversation_commands_and_privacy(client, signed_in, engine, caplog):
    word = "unique" + uuid4().hex
    secret = "sk-" + uuid4().hex
    body = {
        "projectId": None,
        "screen": "manager",
        "text": word + " " + secret,
        "kind": "chat",
        "language": "en",
    }
    headers = signed_in | {"Idempotency-Key": uuid4().hex}
    first = client.post(BASE + "/conversations", json=body, headers=headers)
    assert first.status_code == 200
    assert client.post(BASE + "/conversations", json=body, headers=headers).json() == first.json()
    with engine.connect() as conn:
        assert len(conn.execute(select(t.ask_question.c.id)).all()) == 1
    refused = client.post(
        BASE + "/conversations",
        json=body | {"kind": word},
        headers=signed_in | {"Idempotency-Key": uuid4().hex},
    )
    assert refused.status_code == 422
    assert word not in refused.text and secret not in refused.text
    assert (
        client.post(BASE + "/conversations", json=body | {"text": "different"}, headers=headers).status_code
        == 409
    )
    value = first.json()["value"]
    conversation, question = value["conversationId"], value["questionId"]
    cancel = client.post(
        BASE + "/questions/" + question + "/cancel", headers=signed_in | {"Idempotency-Key": uuid4().hex}
    )
    assert cancel.status_code == 200
    follow = client.post(
        BASE + "/conversations/" + conversation + "/questions",
        json={"text": word, "kind": "chat", "language": "en"},
        headers=signed_in | {"Idempotency-Key": uuid4().hex},
    )
    assert follow.status_code == 200
    deleted = client.delete(
        BASE + "/conversations/" + conversation, headers=signed_in | {"Idempotency-Key": uuid4().hex}
    )
    assert deleted.status_code == 200
    assert (
        client.delete(
            BASE + "/conversations/missing", headers=signed_in | {"Idempotency-Key": uuid4().hex}
        ).status_code
        == 404
    )
    assert (
        client.post(
            BASE + "/questions/missing/cancel", headers=signed_in | {"Idempotency-Key": uuid4().hex}
        ).status_code
        == 404
    )
    assert (
        client.post(
            BASE + "/conversations/missing/questions",
            json={"text": word, "kind": "chat", "language": "en"},
            headers=signed_in | {"Idempotency-Key": uuid4().hex},
        ).status_code
        == 404
    )
    assert client.post(BASE + "/conversations", json=body, headers=signed_in).status_code == 422
    for response in (first, cancel, follow, deleted, client.get(BASE + "/state")):
        assert word not in response.text and secret not in response.text
    assert word not in caplog.text and secret not in caplog.text
    with engine.connect() as conn:
        records = str(conn.execute(select(t.idempotency_record)).all())
        assert word not in records and secret not in records


def test_state_and_authentication(client, signed_in):
    state = client.get(BASE + "/state", headers=signed_in)
    assert state.status_code == 200
    assert state.json()["cheap"]["code"] == "no_account"
    client.cookies.clear()
    assert client.get(BASE + "/state").status_code == 401
    assert client.post(BASE + "/conversations", json={}).status_code == 401


def test_state_account_quota_and_ready(client, signed_in, engine):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import insert, update

    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_account).values(
                id="api-fake",
                provider="openai",
                label="Private",
                status="active",
                kind="api_key",
                quota_exhausted_at=now,
                next_try_at=now + timedelta(hours=1),
            )
        )
        conn.execute(
            insert(t.automatic_model),
            [
                dict(cli="codex", tier=tier, model=model, revision=1, changed_by="owner")
                for tier, model in (("cheap", "small"), ("strong", "large"))
            ],
        )
        for model in ("small", "large"):
            conn.execute(
                insert(t.runtime_account_model).values(
                    allowed=True,
                    account_id="api-fake",
                    model=model,
                    status="available",
                    source="fake",
                    checked_at=now,
                )
            )
    response = client.get(BASE + "/state", headers=signed_in)
    assert response.json()["cheap"]["code"] == "quota"
    assert response.json()["cheap"]["returnsAt"] is not None
    assert "api-fake" not in response.text and "Private" not in response.text
    with engine.begin() as conn:
        conn.execute(
            update(t.runtime_account)
            .where(t.runtime_account.c.id == "api-fake")
            .values(quota_exhausted_at=None, next_try_at=None)
        )
    assert client.get(BASE + "/state").json()["cheap"]["ready"] is True


def test_foreign_resources_and_missing_keys(client, signed_in, engine):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import insert

    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id="another-owner", kind="owner", name="Other"))
        conn.execute(
            insert(t.ask_conversation).values(
                id="foreign",
                actor_id="another-owner",
                screen="manager",
                title="test",
                expires_at=datetime.now(UTC) + timedelta(days=1),
            )
        )
        conn.execute(
            insert(t.ask_question).values(
                id="foreign-question",
                conversation_id="foreign",
                position=1,
                kind="chat",
                language="en",
                text="test",
                state="queued",
            )
        )
    question = {"text": "hello", "kind": "chat", "language": "en"}
    for method, path, body in (
        (client.post, "/conversations/foreign/questions", question),
        (client.post, "/questions/foreign-question/cancel", None),
        (client.delete, "/conversations/foreign", None),
    ):
        assert (
            client.request(
                method.__name__.upper(),
                BASE + path,
                json=body,
                headers=signed_in | {"Idempotency-Key": uuid4().hex},
            ).status_code
            == 404
        )
        assert (
            client.request(method.__name__.upper(), BASE + path, json=body, headers=signed_in).status_code
            == 422
        )
    client.cookies.clear()
    for method, path, body in (
        (client.post, "/conversations/foreign/questions", question),
        (client.post, "/questions/foreign-question/cancel", None),
        (client.delete, "/conversations/foreign", None),
    ):
        assert client.request(method.__name__.upper(), BASE + path, json=body).status_code == 401


def test_delete_preserves_sent_call_and_held_funds(client, signed_in, engine, chat):
    from datetime import UTC, datetime

    from aegisflow.ask_manager import jobs

    now = datetime.now(UTC)
    body = {"projectId": None, "screen": "manager", "text": "hello", "kind": "chat", "language": "en"}
    created = client.post(
        BASE + "/conversations", json=body, headers=signed_in | {"Idempotency-Key": uuid4().hex}
    ).json()["value"]
    claim = jobs.claim(engine, "worker", now=now)
    assert claim is not None
    with engine.begin() as conn:
        chat(conn, question_id=created["questionId"], now=now)
    assert jobs.begin_send(engine, claim, "call", now=now)
    response = client.delete(
        BASE + "/conversations/" + created["conversationId"],
        headers=signed_in | {"Idempotency-Key": uuid4().hex},
    )
    assert response.status_code == 200
    with engine.connect() as conn:
        assert conn.scalar(select(t.ask_call.c.status).where(t.ask_call.c.id == "call")) == "pending"
        assert set(conn.scalars(select(t.budget_fund.c.held_tokens))) == {1000}
        assert conn.scalar(select(t.ask_question.c.id)) is None


@pytest.mark.parametrize(
    "kind,provider_name,cli",
    (("claude_login", "anthropic", "claude"), ("chatgpt", "openai", "codex"), ("api_key", "openai", "codex")),
)
def test_state_identifies_kind_account_and_model(client, signed_in, engine, kind, provider_name, cli):
    from datetime import UTC, datetime

    from sqlalchemy import insert

    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_account).values(
                id="choice", label="Chosen", provider=provider_name, kind=kind, status="active"
            )
        )
        conn.execute(
            insert(t.automatic_model).values(
                cli=cli, tier="cheap", model="chosen", revision=1, changed_by="owner"
            )
        )
        conn.execute(
            insert(t.runtime_account_model).values(
                account_id="choice",
                model="chosen",
                allowed=True,
                status="available",
                source="fake",
                checked_at=now,
            )
        )
    value = client.get(BASE + "/state").json()["cheap"]
    assert value["ready"]
    assert (value["kind"], value["account"], value["model"]) == (
        "api_key" if kind == "api_key" else "subscription",
        "Chosen",
        "chosen",
    )


def test_state_hides_account_identity_from_non_owner(client, signed_in, engine, app, owner):
    from datetime import UTC, datetime

    from sqlalchemy import insert

    from aegisflow.api.security import require_actor
    from aegisflow.api.sessions import Actor

    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_account).values(
                id="private", label="Private", provider="openai", kind="api_key", status="active"
            )
        )
        conn.execute(
            insert(t.automatic_model).values(
                cli="codex", tier="cheap", model="private-model", revision=1, changed_by=owner
            )
        )
        conn.execute(
            insert(t.runtime_account_model).values(
                account_id="private",
                model="private-model",
                allowed=True,
                status="available",
                source="fake",
                checked_at=datetime.now(UTC),
            )
        )
    app.dependency_overrides[require_actor] = lambda: Actor(id=owner, kind="manager")
    try:
        response = client.get(BASE + "/state")
        assert response.status_code == 200
        value = response.json()["cheap"]
        assert value["ready"] and value["kind"] == "api_key"
        assert value["account"] is None and value["model"] is None
        assert "Private" not in response.text and "private-model" not in response.text
    finally:
        app.dependency_overrides.clear()
