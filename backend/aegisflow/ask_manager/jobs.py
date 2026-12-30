"""Hàng đợi chat độc lập; thu hồi quyền gửi theo generation."""

import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from threading import Event, Thread

from sqlalchemy import Connection, Engine, func, select, update

from aegisflow.ask_manager import ledger
from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t
from aegisflow.usage.funds import Fund, lock_rows
from aegisflow.usage.policy_rows import policy_lock

log = logging.getLogger(__name__)


class Claimed(Contract):
    id: str
    generation: int
    worker_id: str
    seconds: int = 30


def _time(conn: Connection, now: datetime | None) -> datetime:
    return now if now is not None else conn.execute(select(func.clock_timestamp())).scalar_one()


def _row(conn, key):
    return conn.execute(
        select(t.ask_question).where(t.ask_question.c.id == key).with_for_update()
    ).one_or_none()


def _mine(row, claimed, at):
    return (
        row is not None
        and row.state == "running"
        and row.worker_id == claimed.worker_id
        and row.generation == claimed.generation
        and row.lease_expires_at > at
    )


def _end(conn, key, at, **values):
    conn.execute(
        update(t.ask_question)
        .where(t.ask_question.c.id == key)
        .values(worker_id=None, lease_expires_at=None, ended_at=at, **values)
    )


def _close_calls(conn, key, at):
    calls = conn.execute(
        select(t.ask_call).where(t.ask_call.c.question_id == key).order_by(t.ask_call.c.number)
    ).all()
    policy_lock(conn)
    funds = conn.execute(
        select(t.budget_fund).where(
            t.budget_fund.c.id.in_(
                select(t.ask_call_fund.c.fund_id)
                .join(t.ask_call, t.ask_call.c.id == t.ask_call_fund.c.call_id)
                .where(t.ask_call.c.question_id == key)
            )
        )
    ).all()
    lock_rows(conn, tuple(Fund.model_validate({k: r._mapping[k] for k in Fund.model_fields}) for r in funds))
    for call in calls:
        if call.status == "settled":
            continue
        if call.send_state == "prepared":
            ledger.release(conn, call.id, now=at)
        elif call.send_state == "sent":
            ledger.mark_unknown(conn, call.id, now=at)
    return any(call.send_state != "prepared" for call in calls)


def claim(
    engine: Engine, worker_id: str, *, seconds: int = 30, now: datetime | None = None
) -> Claimed | None:
    if seconds <= 0:
        raise ValueError("invalid lease")
    with engine.begin() as conn:
        # Tuần tự hóa claim kể cả khi hàng đợi đang rỗng.
        conn.execute(select(func.pg_advisory_xact_lock(70421004)))
        if conn.scalar(select(t.ask_question.c.id).where(t.ask_question.c.state == "running")):
            return None
        while True:
            row = conn.execute(
                select(t.ask_question)
                .where(t.ask_question.c.state == "queued")
                .order_by(t.ask_question.c.created_at, t.ask_question.c.id)
                .limit(1)
                .with_for_update()
            ).one_or_none()
            if row is None:
                return None
            at = _time(conn, now)
            expires = conn.execute(
                select(t.ask_conversation.c.expires_at).where(t.ask_conversation.c.id == row.conversation_id)
            ).scalar_one()
            if expires <= at:
                _end(conn, row.id, at, state="failed", reason="expired")
                continue
            conn.execute(
                update(t.ask_question)
                .where(t.ask_question.c.id == row.id)
                .values(
                    state="running",
                    worker_id=worker_id,
                    generation=row.generation + 1,
                    lease_expires_at=at + timedelta(seconds=seconds),
                )
            )
            return Claimed(id=row.id, generation=row.generation + 1, worker_id=worker_id, seconds=seconds)


def renew(conn: Connection, claimed: Claimed, now: datetime | None = None) -> bool:
    row = _row(conn, claimed.id)
    at = _time(conn, now)
    if row is None or not _mine(row, claimed, at):
        return False
    conn.execute(
        update(t.ask_question)
        .where(t.ask_question.c.id == claimed.id)
        .values(lease_expires_at=max(row.lease_expires_at, at + timedelta(seconds=claimed.seconds)))
    )
    return True


def begin_send(engine: Engine, claimed: Claimed, call_id: str, now: datetime | None = None) -> bool:
    with engine.begin() as conn:
        row = _row(conn, claimed.id)
        at = _time(conn, now)
        if not _mine(row, claimed, at):
            return False
        if conn.scalar(select(t.ask_call.c.question_id).where(t.ask_call.c.id == call_id)) != claimed.id:
            return False
        return ledger.sent(conn, call_id, claimed.generation, now=at)


def finish(
    conn: Connection,
    claimed: Claimed,
    *,
    answer: dict | None = None,
    reason: str | None = None,
    now: datetime | None = None,
) -> bool:
    row = _row(conn, claimed.id)
    at = _time(conn, now)
    if not _mine(row, claimed, at):
        return False
    if (answer is None) == (reason is None):
        raise ValueError("invalid result")
    _close_calls(conn, claimed.id, at)
    _end(conn, claimed.id, at, state="done" if answer is not None else "failed", answer=answer, reason=reason)
    return True


def waiting(conn, claimed, now=None):
    row = _row(conn, claimed.id)
    at = _time(conn, now)
    if not _mine(row, claimed, at):
        return False
    conn.execute(update(t.ask_question).where(t.ask_question.c.id == claimed.id).values(reason="busy"))
    return True


def cancel(conn: Connection, question_id: str, now: datetime | None = None) -> bool:
    row = _row(conn, question_id)
    at = _time(conn, now)
    if row is None or row.state not in ("queued", "running"):
        return False
    _close_calls(conn, question_id, at)
    _end(conn, question_id, at, state="cancelled")
    return True


def recover(engine: Engine, now: datetime | None = None) -> int:
    with engine.begin() as conn:
        conn.execute(select(func.pg_advisory_xact_lock(70421004)))
        rows = conn.execute(
            select(t.ask_question)
            .where(t.ask_question.c.state == "running")
            .order_by(t.ask_question.c.id)
            .with_for_update()
        ).all()
        count = 0
        for row in rows:
            at = _time(conn, now)
            if row.lease_expires_at > at:
                continue
            sent = _close_calls(conn, row.id, at)
            if not sent and row.generation <= 2:
                conn.execute(
                    update(t.ask_question)
                    .where(t.ask_question.c.id == row.id)
                    .values(state="queued", worker_id=None, lease_expires_at=None)
                )
            else:
                _end(conn, row.id, at, state="failed", reason="worker_lost")
            count += 1
        return count


class AskCycle:
    def __init__(self, engine: Engine, worker_id: str, answer: Callable[[Claimed, Callable[[], bool]], None]):
        self.engine, self.worker_id, self.answer = engine, worker_id, answer

    def run(self, stopping: Callable[[], bool]) -> None:
        idle = Event()
        while not stopping():
            try:
                recover(self.engine)
                claimed = claim(self.engine, self.worker_id)
                if claimed is None:
                    for _ in range(10):
                        if stopping():
                            return
                        idle.wait(0.1)
                    continue
                self._answer(claimed, stopping)
            except Exception as error:
                log.error("ask_cycle %s", type(error).__name__)
                idle.wait(1)

    def _answer(self, claimed: Claimed, stopping: Callable[[], bool]) -> None:
        lost, done = Event(), Event()

        def still_mine() -> bool:
            if stopping() or lost.is_set() or done.is_set():
                return False
            try:
                with self.engine.begin() as conn:
                    valid = renew(conn, claimed)
            except Exception:
                valid = False
            if not valid:
                lost.set()
            return valid

        def heartbeat():
            while not done.wait(10):
                if not still_mine():
                    return

        helper = Thread(target=heartbeat, daemon=True)
        helper.start()
        try:
            if still_mine():
                self.answer(claimed, still_mine)
        except Exception as error:
            log.error("ask_answer %s %s", type(error).__name__, claimed.id)
            with self.engine.begin() as conn:
                finish(conn, claimed, reason="internal_error")
        finally:
            done.set()
            helper.join()
