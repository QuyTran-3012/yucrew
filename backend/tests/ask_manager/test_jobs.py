from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from sqlalchemy import insert, select, update

from aegisflow.ask_manager import jobs
from aegisflow.db import tables as t
from tests.ask_manager.test_ledger import chat as chat
from tests.ask_manager.test_ledger import receipt
from tests.usage import NOW


@pytest.fixture
def question(engine, owner):
    def create(key="question", expired=False):
        with engine.begin() as conn:
            conn.execute(
                insert(t.ask_conversation).values(
                    id=key,
                    actor_id=owner,
                    screen="manager",
                    title="Test",
                    expires_at=NOW + timedelta(days=-1 if expired else 1),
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
                    created_at=NOW,
                )
            )
        return key

    return create


def row(engine):
    with engine.connect() as conn:
        return conn.execute(select(t.ask_question).where(t.ask_question.c.id == "question")).one()


def test_claim_race_twenty_times(engine, question):
    question()
    question("second")
    for _ in range(20):
        barrier = Barrier(2, timeout=10)

        def take(worker, gate=barrier):
            gate.wait()
            return jobs.claim(engine, worker, now=NOW)

        with ThreadPoolExecutor(2) as pool:
            results = tuple(pool.map(take, ("a", "b")))
        winner = next(r for r in results if r is not None)
        assert sum(r is not None for r in results) == 1
        assert winner.id == "question"
        with engine.begin() as conn:
            conn.execute(
                update(t.ask_question)
                .where(t.ask_question.c.id == winner.id)
                .values(
                    state="queued",
                    worker_id=None,
                    lease_expires_at=None,
                )
            )


def test_expired_and_retry_fencing(engine, question, chat):
    question("expired", expired=True)
    question()
    old = jobs.claim(engine, "a", now=NOW)
    assert old is not None
    later = NOW + timedelta(seconds=31)
    assert jobs.recover(engine, now=later) == 1
    new = jobs.claim(engine, "b", now=later)
    assert new is not None and new.generation == 2
    stale_generation = old.model_copy(update={"worker_id": new.worker_id})
    with engine.begin() as conn:
        chat(conn, generation=old.generation)
        for invalid in (old, stale_generation):
            assert not jobs.renew(conn, invalid, now=later)
            assert not jobs.finish(conn, invalid, answer={"blocks": []}, now=later)
    for invalid in (old, stale_generation):
        assert not jobs.begin_send(engine, invalid, "call", now=later)
    assert jobs.recover(engine, now=later + timedelta(seconds=31)) == 1
    third = jobs.claim(engine, "c", now=later + timedelta(seconds=31))
    assert third is not None
    assert jobs.recover(engine, now=later + timedelta(seconds=62)) == 1
    assert (row(engine).state, row(engine).reason) == ("failed", "worker_lost")
    with engine.connect() as conn:
        assert (
            conn.scalar(select(t.ask_question.c.reason).where(t.ask_question.c.id == "expired")) == "expired"
        )
        assert conn.scalar(select(t.ask_call.c.status)) == "settled"


@pytest.mark.parametrize("settled", [False, True])
def test_sent_never_retried_and_prepared_released(engine, question, chat, settled):
    from aegisflow.ask_manager import ledger

    question()
    claimed = jobs.claim(engine, "a", now=NOW)
    assert claimed is not None
    with engine.begin() as conn:
        chat(conn)
    assert jobs.begin_send(engine, claimed, "call", now=NOW)
    with engine.connect() as conn:
        assert conn.scalar(select(t.ask_call.c.send_state)) == "sent"
    assert not jobs.begin_send(engine, claimed, "call", now=NOW)
    with engine.begin() as conn:
        if settled:
            ledger.settle(conn, "call", receipt(), now=NOW)
        chat(conn, "second", number=2)
    assert jobs.recover(engine, now=NOW + timedelta(seconds=31)) == 1
    assert row(engine).reason == "worker_lost"
    assert jobs.claim(engine, "b", now=NOW + timedelta(seconds=31)) is None
    with engine.connect() as conn:
        calls = {r.id: r for r in conn.execute(select(t.ask_call))}
        assert calls["call"].status == ("settled" if settled else "pending")
        assert calls["second"].status == "settled"
        assert set(conn.scalars(select(t.budget_fund.c.held_tokens))) == ({0} if settled else {1000})


def test_finish_renew_cancel(engine, question, chat):
    question()
    claimed = jobs.claim(engine, "a", now=NOW)
    assert claimed is not None
    with engine.begin() as conn:
        assert jobs.renew(conn, claimed, now=NOW + timedelta(seconds=20))
        chat(conn)
    assert jobs.begin_send(engine, claimed, "call", now=NOW + timedelta(seconds=31))
    with engine.begin() as conn:
        assert jobs.cancel(conn, claimed.id, now=NOW + timedelta(seconds=32))
        assert not jobs.renew(conn, claimed, now=NOW + timedelta(seconds=33))
        assert not jobs.finish(conn, claimed, reason="internal_error", now=NOW)
        assert conn.scalar(select(t.ask_call.c.status)) == "pending"
    question("done")
    done = jobs.claim(engine, "b", now=NOW)
    assert done is not None
    with engine.begin() as conn:
        assert jobs.finish(conn, done, answer={"blocks": []}, now=NOW)
    assert not jobs.begin_send(engine, claimed, "call", now=NOW)


def test_queued_cancel_and_expired_finish(engine, question, chat):
    question()
    with engine.begin() as conn:
        chat(conn)
        assert jobs.cancel(conn, "question", now=NOW)
        assert not jobs.cancel(conn, "question", now=NOW)
        assert conn.scalar(select(t.ask_call.c.status)) == "settled"
    question("other")
    claimed = jobs.claim(engine, "a", now=NOW)
    assert claimed is not None
    with engine.begin() as conn:
        assert not jobs.finish(conn, claimed, answer={"blocks": []}, now=NOW + timedelta(seconds=30))
        assert not jobs.renew(conn, claimed, now=NOW + timedelta(seconds=30))
