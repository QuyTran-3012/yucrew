import json

from .test_event_hub import live as live


def test_missing_question_is_404_before_stream(live):
    response = live[1](path="/api/v1/ask-manager/questions/missing/events")
    assert response.status == 404
    assert json.loads(response.read())["code"] == "not_found"


def test_pending_question_emits_state(live, client, signed_in):
    response = client.post(
        "/api/v1/ask-manager/conversations",
        json={"projectId": None, "screen": "manager", "text": "hello", "kind": "chat", "language": "en"},
        headers=signed_in | {"Idempotency-Key": "stream-test"},
    )
    assert response.status_code == 200
    identity = response.json()["value"]["questionId"]
    stream = live[1](path=f"/api/v1/ask-manager/questions/{identity}/events")
    assert stream.status == 200
    assert stream.readline().decode().strip() == "event: state"


def start(client, signed_in, project=None):
    from uuid import uuid4

    response = client.post(
        "/api/v1/ask-manager/conversations",
        json={"projectId": project, "screen": "manager", "text": "hello", "kind": "chat", "language": "en"},
        headers=signed_in | {"Idempotency-Key": uuid4().hex},
    )
    assert response.status_code == 200
    return response.json()["value"]


def event(response):
    from .test_stream import frame

    lines = frame(response)
    assert lines
    if lines == [": keep-alive"]:
        return event(response)
    return lines[0][7:], json.loads(lines[1][6:])


def test_done_blocks_and_answer_in_order(live, client, signed_in, engine):
    from datetime import UTC, datetime

    from sqlalchemy import update

    from aegisflow.db import tables as t

    ids = start(client, signed_in)
    answer = {
        "blocks": [{"kind": "finding", "text": "first"}, {"kind": "maybe", "text": "second"}],
        "sources": [],
        "no_source": True,
    }
    with engine.begin() as conn:
        conn.execute(
            update(t.ask_question)
            .where(t.ask_question.c.id == ids["questionId"])
            .values(state="done", ended_at=datetime.now(UTC), answer=answer)
        )
    response = live[1](path=f"/api/v1/ask-manager/questions/{ids['questionId']}/events")
    assert event(response) == ("state", {"state": "done", "reason": None})
    assert event(response)[1]["block"]["text"] == "first"
    assert event(response)[1]["block"]["text"] == "second"
    kind, data = event(response)
    assert kind == "answer"
    assert (
        data
        == client.get("/api/v1/ask-manager/conversations/" + ids["conversationId"]).json()["questions"][0]
    )
    assert response.read() == b""


def test_limit_disconnect_and_idle_pool(live, client, signed_in):
    from .test_event_hub import wait_for

    identity = start(client, signed_in)["questionId"]
    path = f"/api/v1/ask-manager/questions/{identity}/events"
    responses = [live[1](path=path) for _ in range(3)]
    assert all(r.status == 200 for r in responses)
    refused = live[1](path=path)
    assert refused.status == 429
    assert json.loads(refused.read())["code"] == "too_many_streams"
    wait_for(lambda: live[0].state.engine.pool.checkedout() == 0)
    live[4](responses[0])
    wait_for(lambda: live[0].state.ask_stream_counts.get(next(iter(live[0].state.ask_stream_counts)), 0) == 2)
    assert live[1](path=path).status == 200


def test_deleted_and_session_ended(live, client, signed_in, engine):
    from datetime import UTC, datetime

    from sqlalchemy import delete

    from aegisflow.api.sessions import revoke
    from aegisflow.db import tables as t

    ids = start(client, signed_in)
    response = live[1](path=f"/api/v1/ask-manager/questions/{ids['questionId']}/events")
    assert event(response)[0] == "state"
    with engine.begin() as conn:
        conn.execute(delete(t.ask_conversation).where(t.ask_conversation.c.id == ids["conversationId"]))
    assert event(response) == ("hidden", {"id": ids["questionId"]})
    ids = start(client, signed_in)
    response = live[1](path=f"/api/v1/ask-manager/questions/{ids['questionId']}/events")
    assert event(response)[0] == "state"
    with engine.begin() as conn:
        revoke(conn, datetime.now(UTC))
    assert event(response) == ("closed", {"reason": "session_ended"})


def test_membership_removed_between_blocks(live, client, signed_in, engine, member_project, monkeypatch):
    from datetime import UTC, datetime

    from sqlalchemy import delete, update

    from aegisflow.api import ask_stream
    from aegisflow.db import tables as t

    project = member_project("stream-project")
    ids = start(client, signed_in, project)
    answer = {
        "blocks": [{"kind": "finding", "text": "first"}, {"kind": "finding", "text": "lateruniqueword"}],
        "sources": [],
        "no_source": True,
    }
    with engine.begin() as conn:
        conn.execute(
            update(t.ask_question)
            .where(t.ask_question.c.id == ids["questionId"])
            .values(state="done", ended_at=datetime.now(UTC), answer=answer)
        )
    original = ask_stream._read
    calls = 0

    def read(*args):
        nonlocal calls
        calls += 1
        if calls == 3:
            with engine.begin() as conn:
                conn.execute(delete(t.project_member).where(t.project_member.c.project_id == project))
        return original(*args)

    monkeypatch.setattr(ask_stream, "_read", read)
    response = live[1](path=f"/api/v1/ask-manager/questions/{ids['questionId']}/events")
    assert event(response)[0] == "state"
    assert event(response)[1]["block"]["text"] == "first"
    assert event(response) == ("hidden", {"id": ids["questionId"]})
    assert b"lateruniqueword" not in response.read()


def test_withdrawn_library_between_blocks(live, client, signed_in, engine, monkeypatch):
    from datetime import UTC, datetime

    from sqlalchemy import insert, update

    from aegisflow.api import ask_stream
    from aegisflow.db import tables as t

    ids = start(client, signed_in)
    source = dict(kind="document", project_id=None, source_id="piece", version=None, digest="digest")
    answer = dict(
        blocks=[dict(kind="finding", text="first"), dict(kind="finding", text="lateruniqueword")],
        sources=[source],
        no_source=False,
    )
    with engine.begin() as conn:
        conn.execute(
            insert(t.ask_library).values(
                id="piece",
                kind="document",
                project_id=None,
                source_id="doc",
                part=0,
                version="1",
                digest="digest",
                title="title",
                body="body",
                tags=[],
                source_at=datetime.now(UTC),
            )
        )
        conn.execute(insert(t.ask_source).values(question_id=ids["questionId"], **source))
        conn.execute(
            update(t.ask_question)
            .where(t.ask_question.c.id == ids["questionId"])
            .values(state="done", ended_at=datetime.now(UTC), answer=answer)
        )
    original = ask_stream._read
    calls = 0

    def read(*args):
        nonlocal calls
        calls += 1
        if calls == 3:
            with engine.begin() as conn:
                conn.execute(
                    update(t.ask_library)
                    .where(t.ask_library.c.id == "piece")
                    .values(withdrawn_at=datetime.now(UTC))
                )
        return original(*args)

    monkeypatch.setattr(ask_stream, "_read", read)
    response = live[1](path=f"/api/v1/ask-manager/questions/{ids['questionId']}/events")
    assert event(response)[0] == "state"
    assert event(response)[1]["block"]["text"] == "first"
    assert event(response) == ("hidden", {"id": ids["questionId"]})
    assert b"lateruniqueword" not in response.read()


def test_state_change_and_cancelled(live, client, signed_in, engine):
    from datetime import UTC, datetime

    from sqlalchemy import update

    from aegisflow.db import tables as t

    ids = start(client, signed_in)
    response = live[1](path=f"/api/v1/ask-manager/questions/{ids['questionId']}/events")
    assert event(response) == ("state", {"state": "queued", "reason": None})
    with engine.begin() as conn:
        conn.execute(
            update(t.ask_question)
            .where(t.ask_question.c.id == ids["questionId"])
            .values(state="cancelled", ended_at=datetime.now(UTC))
        )
    assert event(response) == ("state", {"state": "cancelled", "reason": None})
    assert response.read() == b""


def test_shutdown_ends_waiting_question(live, client, signed_in):
    import asyncio

    ids = start(client, signed_in)
    response = live[1](path=f"/api/v1/ask-manager/questions/{ids['questionId']}/events")
    assert event(response)[0] == "state"
    asyncio.run_coroutine_threadsafe(live[2].lifespan.shutdown(), live[3]).result(timeout=1)
    live[2].should_exit = True
    assert response.read() == b""


def test_foreign_and_expired_questions_are_indistinguishable(live, client, signed_in, engine):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import insert, update

    from aegisflow.db import tables as t

    ids = start(client, signed_in)
    with engine.begin() as conn:
        conn.execute(
            update(t.ask_conversation)
            .where(t.ask_conversation.c.id == ids["conversationId"])
            .values(expires_at=datetime.now(UTC) - timedelta(days=1))
        )
        conn.execute(insert(t.actor).values(id="other", kind="owner", name="Other"))
        conn.execute(
            insert(t.ask_conversation).values(
                id="foreign",
                actor_id="other",
                screen="manager",
                title="title",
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
                text="hello",
                state="queued",
            )
        )
    bodies = []
    for identity in ("missing", ids["questionId"], "foreign-question"):
        response = live[1](path=f"/api/v1/ask-manager/questions/{identity}/events")
        assert response.status == 404
        body = json.loads(response.read())
        assert body.pop("trace_id")
        bodies.append(body)
    assert bodies[0] == bodies[1] == bodies[2]


def test_reconnect_reads_current_failed_state(live, client, signed_in, engine):
    from datetime import UTC, datetime

    from sqlalchemy import func, select, update

    from aegisflow.db import tables as t

    ids = start(client, signed_in)
    path = f"/api/v1/ask-manager/questions/{ids['questionId']}/events"
    first = live[1](path=path)
    assert event(first) == ("state", {"state": "queued", "reason": None})
    live[4](first)
    with engine.begin() as conn:
        conn.execute(
            update(t.ask_question)
            .where(t.ask_question.c.id == ids["questionId"])
            .values(state="failed", reason="provider_unknown", ended_at=datetime.now(UTC))
        )
    again = live[1](path=path, **{"Last-Event-ID": "999"})
    assert event(again) == ("state", {"state": "failed", "reason": "provider_unknown"})
    assert again.read() == b""
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.ask_question)) == 1


def test_no_database_read_on_the_event_loop(live, client, signed_in, monkeypatch):
    import threading

    from .test_event_hub import wait_for

    sessions = live[0].state.sessions
    original, seen = sessions.peek, []

    def peek(token):
        seen.append(threading.current_thread())
        return original(token)

    monkeypatch.setattr(sessions, "peek", peek)
    ids = start(client, signed_in)
    response = live[1](path=f"/api/v1/ask-manager/questions/{ids['questionId']}/events")
    assert event(response)[0] == "state"
    wait_for(lambda: len(seen) >= 2)
    assert live[3]._thread_id not in {thread.ident for thread in seen}


def test_session_ended_between_blocks(live, client, signed_in, engine, monkeypatch):
    from datetime import UTC, datetime

    from sqlalchemy import update

    from aegisflow.api import ask_stream
    from aegisflow.api.sessions import revoke
    from aegisflow.db import tables as t

    ids = start(client, signed_in)
    blocks = [{"kind": "finding", "text": "first"}, {"kind": "finding", "text": "lateruniqueword"}]
    with engine.begin() as conn:
        conn.execute(
            update(t.ask_question)
            .where(t.ask_question.c.id == ids["questionId"])
            .values(
                state="done",
                ended_at=datetime.now(UTC),
                answer={"blocks": blocks, "sources": [], "no_source": True},
            )
        )
    original, calls = ask_stream._read, []

    def read(*args):
        item = original(*args)
        calls.append(1)
        if len(calls) == 2:
            with engine.begin() as conn:
                revoke(conn, datetime.now(UTC))
        return item

    monkeypatch.setattr(ask_stream, "_read", read)
    response = live[1](path=f"/api/v1/ask-manager/questions/{ids['questionId']}/events")
    assert event(response)[0] == "state"
    assert event(response)[1]["block"]["text"] == "first"
    assert event(response) == ("closed", {"reason": "session_ended"})
    assert b"lateruniqueword" not in response.read()
