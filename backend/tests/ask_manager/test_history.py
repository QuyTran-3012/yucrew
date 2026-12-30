from datetime import UTC, datetime, timedelta

from sqlalchemy import insert, select

from aegisflow.db import tables as t
from tests.ask_manager.test_ledger import chat as chat


def test_prune_removes_only_expired_conversations(engine, owner):
    from aegisflow.ask_manager.history import prune

    now = datetime.now(UTC)
    with engine.begin() as conn:
        for key, expiry in (("expired", now - timedelta(seconds=1)), ("live", now + timedelta(days=1))):
            conn.execute(
                insert(t.ask_conversation).values(
                    id=key, actor_id=owner, screen="manager", title="Test", expires_at=expiry
                )
            )
            conn.execute(
                insert(t.ask_question).values(
                    id=key,
                    conversation_id=key,
                    position=1,
                    kind="chat",
                    language="en",
                    text="Test",
                    state="queued",
                )
            )
    assert prune(engine, now) == 1
    with engine.connect() as conn:
        assert tuple(conn.scalars(select(t.ask_conversation.c.id))) == ("live",)
        assert tuple(conn.scalars(select(t.ask_question.c.id))) == ("live",)


def test_prune_preserves_sent_call_and_funds(engine, owner, chat):
    from aegisflow.ask_manager import jobs
    from aegisflow.ask_manager.history import prune
    from tests.usage import NOW

    with engine.begin() as conn:
        conn.execute(
            insert(t.ask_conversation).values(
                id="question",
                actor_id=owner,
                screen="manager",
                title="Test",
                expires_at=NOW + timedelta(seconds=1),
            )
        )
        conn.execute(
            insert(t.ask_question).values(
                id="question",
                conversation_id="question",
                position=1,
                kind="chat",
                language="en",
                text="Test",
                state="queued",
                created_at=NOW,
            )
        )
    claimed = jobs.claim(engine, "worker", now=NOW)
    assert claimed is not None
    with engine.begin() as conn:
        chat(conn)
    assert jobs.begin_send(engine, claimed, "call", now=NOW)
    assert prune(engine, NOW + timedelta(seconds=2)) == 1
    with engine.connect() as conn:
        assert conn.scalar(select(t.ask_call.c.status).where(t.ask_call.c.id == "call")) == "pending"
        assert set(conn.scalars(select(t.budget_fund.c.held_tokens))) == {1000}
        assert conn.scalar(select(t.ask_question.c.id)) is None


def test_start_validation_and_draft_permissions(engine, owner, member_project):
    import pytest

    from aegisflow.api.errors import ApiError
    from aegisflow.ask_manager.history import NewQuestion, start

    project = member_project("A")
    with engine.begin() as conn:
        for text in (" ", "x" * 4001, "a\x00b", "\ud800"):
            with pytest.raises(ApiError, match="invalid_question"):
                start(
                    conn, owner, "a" * 64, project, "ask", NewQuestion(text=text, kind="chat", language="en")
                )
        with pytest.raises(ApiError, match="invalid_question"):
            start(
                conn,
                owner,
                "a" * 64,
                project,
                "bad screen",
                NewQuestion(text="x", kind="chat", language="en"),
            )
        with pytest.raises(ApiError):
            start(conn, owner, "a" * 64, project, "ask", NewQuestion(text="x", kind="draft", language="en"))
        result = start(
            conn,
            owner,
            "b" * 64,
            project,
            "registry:stage",
            NewQuestion(text=" x ", kind="draft", language="vi"),
        )
        assert result.created and result.state == "queued"
        conn.execute(insert(t.actor).values(id="manager", kind="manager", name="Manager"))
        conn.execute(insert(t.project_member).values(actor_id="manager", project_id=project))
        with pytest.raises(ApiError, match="forbidden"):
            start(
                conn,
                "manager",
                "d" * 64,
                project,
                "registry:stage",
                NewQuestion(text="x", kind="draft", language="en"),
            )


def test_idempotency_masking_and_membership(engine, owner, member_project):
    import pytest
    from sqlalchemy import delete

    from aegisflow.api.errors import ApiError
    from aegisflow.ask_manager.history import NewQuestion, ask, start

    project = member_project("A")
    secret = "sk-" + "a" * 40
    question = NewQuestion(text="x" * 74 + " " + secret, kind="chat", language="en")
    with engine.begin() as conn:
        first = start(conn, owner, "c" * 64, project, "manager", question)
        again = start(conn, owner, "c" * 64, project, "manager", question)
        assert first.created and not again.created and first.question_id == again.question_id
        with pytest.raises(ApiError, match="idempotency_conflict"):
            start(
                conn, owner, "c" * 64, project, "manager", question.model_copy(update={"text": "different"})
            )
        for table in (table for name, table in t.metadata.tables.items() if name.startswith("ask_")):
            assert all("sk-a" not in str(row) for row in conn.execute(select(table)))
        assert conn.scalar(select(t.ask_question_project.c.project_id)) == project
        conn.execute(delete(t.project_member).where(t.project_member.c.project_id == project))
        with pytest.raises(ApiError, match="not_found"):
            ask(conn, owner, "d" * 64, first.conversation_id, question)


def test_question_limits_expiry_and_positions(engine, owner):
    import pytest
    from sqlalchemy import update

    from aegisflow.api.errors import ApiError
    from aegisflow.ask_manager.history import NewQuestion, ask, start

    now = datetime.now(UTC)
    q = NewQuestion(text="hello\nworld", kind="chat", language="en")
    with engine.begin() as conn:
        first = start(conn, owner, "1" * 64, None, "ask", q, now)
        with pytest.raises(ApiError, match="question_open"):
            ask(conn, owner, "2" * 64, first.conversation_id, q, now)
        conn.execute(
            update(t.ask_question)
            .where(t.ask_question.c.id == first.question_id)
            .values(state="cancelled", ended_at=now)
        )
        second = ask(conn, owner, "2" * 64, first.conversation_id, q, now)
        assert (
            conn.scalar(select(t.ask_question.c.position).where(t.ask_question.c.id == second.question_id))
            == 2
        )
        row = conn.execute(
            select(t.ask_conversation).where(t.ask_conversation.c.id == first.conversation_id)
        ).one()
        assert row.expires_at == now + timedelta(days=30) and row.title == "hello world"
        for n in range(3, 7):
            start(conn, owner, str(n) * 64, None, "ask", q, now)
        with pytest.raises(ApiError, match="too_many_open"):
            start(conn, owner, "7" * 64, None, "ask", q, now)
        with pytest.raises(ApiError, match="not_found"):
            ask(conn, owner, "8" * 64, first.conversation_id, q, now + timedelta(days=30))
        with pytest.raises(ApiError, match="not_found"):
            start(conn, owner, "1" * 64, None, "ask", q, now + timedelta(days=30))
        conn.execute(insert(t.actor).values(id="other", kind="manager", name="Other"))
        with pytest.raises(ApiError, match="not_found"):
            ask(conn, "other", "8" * 64, first.conversation_id, q, now)
        with pytest.raises(ApiError, match="not_found"):
            ask(conn, owner, "8" * 64, "missing", q, now)
        with pytest.raises(ApiError, match="not_found"):
            ask(conn, owner, "8" * 64, "missing\x00", q, now)
        with pytest.raises(ApiError, match="invalid_question"):
            ask(conn, owner, "8" * 64, "missing", q.model_copy(update={"text": " "}), now)


def test_concurrent_questions_are_serialized(engine, owner):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from sqlalchemy import func, update

    from aegisflow.api.errors import ApiError
    from aegisflow.ask_manager.history import NewQuestion, ask, start

    q = NewQuestion(text="hello", kind="chat", language="en")
    barrier = Barrier(2, timeout=10)

    def create(key):
        barrier.wait()
        with engine.begin() as conn:
            return start(conn, owner, key, None, "ask", q)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(create, ["a" * 64] * 2))
    assert sorted(result.created for result in results) == [False, True]
    conversation = results[0].conversation_id
    with engine.begin() as conn:
        conn.execute(update(t.ask_question).values(state="cancelled", ended_at=datetime.now(UTC)))
    barrier = Barrier(2, timeout=10)

    def follow(key):
        barrier.wait()
        try:
            with engine.begin() as conn:
                ask(conn, owner, key, conversation, q)
            return "created"
        except ApiError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(follow, ["b" * 64, "c" * 64]))
    assert sorted(outcomes) == ["created", "question_open"]
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.ask_question)) == 2


def test_stop_and_remove_only_own(engine, owner):
    from aegisflow.ask_manager.history import NewQuestion, remove, start, stop

    q = NewQuestion(text="hello", kind="chat", language="en")
    with engine.begin() as conn:
        conn.execute(insert(t.actor).values(id="other", kind="manager", name="Other"))
        first = start(conn, owner, "a" * 64, None, "ask", q)
        for key in ("missing", "a\x00"):
            assert stop(conn, owner, key) is None and not remove(conn, owner, key)
        assert stop(conn, "other", first.question_id) is None
        assert not remove(conn, "other", first.conversation_id)
        assert conn.scalar(select(t.ask_question.c.state)) == "queued"
        assert stop(conn, owner, first.question_id) == "cancelled"
        assert stop(conn, owner, first.question_id) == "cancelled"
        assert remove(conn, owner, first.conversation_id)
        assert not remove(conn, owner, first.conversation_id)
        assert conn.scalar(select(t.ask_question.c.id)) is None
