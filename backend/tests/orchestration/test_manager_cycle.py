"""Vòng Manager tách giao dịch, giữ quyền và đối soát lượt gọi."""

import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select, update

from aegisflow.ask_manager import provider
from aegisflow.contracts.entities import ErrorKind
from aegisflow.contracts.usage import UsageRecord
from aegisflow.db import tables as t
from aegisflow.manager.ticket import Ticket
from aegisflow.orchestration.commit import fail_attempt
from aegisflow.orchestration.policy import EnginePolicy
from tests.manager.test_ticket import payload
from tests.orchestration.conftest import REGISTRY


@pytest.fixture
def cycle_case(engine, db, commit_case):
    from aegisflow.manager.cycle import CaseCycle

    case = commit_case("implement")
    with engine.begin() as conn:
        conn.execute(update(t.request).values(extra_attempts=4))
        fail_attempt(
            conn, case.lease, ErrorKind.NO_CHANGE, registry=REGISTRY, policy=EnginePolicy(), now=case.at
        )
    clock = [case.at]
    calls = []
    account = SimpleNamespace(id="fake-account", model="strong-model", kind="api_key", cli="codex")

    def answer(*args, **kwargs):
        calls.append(kwargs["call_id"])
        value = payload("ask_owner")
        value["evidence"][0]["source"] = "history"
        return provider.Answered(
            text=json.dumps(value),
            truncated=False,
            usage=UsageRecord(
                provider="openai",
                model=account.model,
                adapter_namespace="ask_manager",
                adapter_call_key=kwargs["call_id"],
                input_total=20,
                output_total=10,
            ),
        )

    cycle = CaseCycle(
        engine,
        "worker-one",
        REGISTRY,
        case.store,
        pick=lambda conn, **kwargs: account,
        call=answer,
        clock=lambda: clock[0],
    )
    yield SimpleNamespace(cycle=cycle, case=case, clock=clock, calls=calls, answer=answer)
    db.rollback()
    assert_no_orphan(db)


def test_happy_path_outside_transactions(engine, db, cycle_case, active_transactions):
    item = cycle_case

    def ask(*args, **kwargs):
        assert not active_transactions
        with engine.connect() as conn:
            row = conn.execute(select(t.manager_case)).one()
            assert row.state == "asking" and row.claim_owner == "worker-one"
            assert conn.scalar(select(t.reservation.c.status)) == "held"
        return item.answer(*args, **kwargs)

    item.cycle.call = ask
    assert item.cycle.run()
    row = db.execute(select(t.manager_case)).one()
    assert row.state == "decided" and row.action == "ask_owner"
    assert row.claim_owner is None and row.ticket["cause"] == "failed"
    assert db.scalar(select(t.request.c.blocked_reason)) == "manager_question"
    call = db.execute(select(t.manager_call)).one()
    assert (call.account_id, call.model, call.state) == ("fake-account", "strong-model", "answered")
    usage = db.execute(select(t.usage_record)).one()
    assert usage.payload["adapter_namespace"] == "manager"
    assert call.usage_id == usage.id
    assert db.scalar(select(t.reservation.c.spent_tokens)) == 30
    scopes = set(db.scalars(select(t.budget_fund.c.scope)))
    assert {"request", "global_day", "project_day"} <= scopes
    assert not item.cycle.run() and len(item.calls) == 1


@pytest.mark.parametrize("change", ["claim", "cancel"])
def test_late_answer_is_discarded(engine, db, cycle_case, change):
    item = cycle_case

    def ask(*args, **kwargs):
        with engine.begin() as conn:
            if change == "claim":
                conn.execute(update(t.manager_case).values(claim_owner="worker-two"))
            else:
                conn.execute(update(t.request).values(status="cancelled"))
        return item.answer(*args, **kwargs)

    item.cycle.call = ask
    item.cycle.run()
    row = db.execute(select(t.manager_case)).one()
    assert row.ticket is None and row.action is None
    assert db.scalar(select(t.reservation.c.status)) == "settled"
    if change == "cancel":
        assert db.scalar(select(t.request.c.status)) == "cancelled"


class Killed(BaseException):
    pass


def test_answer_cannot_save_evidence_missing_from_case(engine, db, cycle_case, monkeypatch):
    from aegisflow.manager import cycle, evidence
    from tests.manager.test_diagnose import case

    item = cycle_case
    diagnosis = case(pieces=(evidence.Piece(id="history", text="ok"),))
    monkeypatch.setattr(cycle.evidence, "collect", lambda *args, **kwargs: diagnosis)
    original_answer = item.answer

    def answer(*args, **kwargs):
        result = original_answer(*args, **kwargs)
        value = payload("ask_owner")
        value["evidence"][0]["source"] = "missing"
        return result.model_copy(update={"text": json.dumps(value)})

    item.cycle.call = answer
    original_send = item.cycle._send

    def stop_after_answer(*args, **kwargs):
        original_send(*args, **kwargs)
        raise Killed()

    monkeypatch.setattr(item.cycle, "_send", stop_after_answer)
    with pytest.raises(Killed):
        item.cycle.run()
    assert db.scalar(select(t.manager_call.c.state)) == "answered"
    assert db.scalar(select(t.manager_case.c.ticket)) is None
    assert db.scalar(select(t.reservation.c.status)) == "settled"


@pytest.mark.parametrize("sent", [False, True])
def test_crash_reconciles_before_retry(engine, db, cycle_case, monkeypatch, sent):
    item = cycle_case
    original = item.cycle._send

    def killed(*args, **kwargs):
        raise Killed()

    if sent:
        item.cycle.call = killed
    else:
        monkeypatch.setattr(item.cycle, "_send", killed)
    with pytest.raises(Killed):
        item.cycle.run()
    item.clock[0] += timedelta(seconds=46)
    monkeypatch.setattr(item.cycle, "_send", original)
    item.cycle.call = item.answer
    assert item.cycle.run()
    assert db.scalar(select(t.manager_case.c.state)) == "decided"
    rows = db.execute(select(t.manager_call).order_by(t.manager_call.c.created_at, t.manager_call.c.id)).all()
    assert sorted(r.state for r in rows) == (["answered", "unknown"] if sent else ["answered", "not_sent"])
    statuses = set(db.scalars(select(t.reservation.c.status)))
    assert statuses == ({"settled", "pending"} if sent else {"settled"})


def test_total_calls_never_exceeds_two_after_crash(engine, db, cycle_case):
    item = cycle_case

    def killed(*args, **kwargs):
        raise Killed()

    item.cycle.call = killed
    for _ in range(2):
        with pytest.raises(Killed):
            item.cycle.run()
        item.clock[0] += timedelta(seconds=46)
    assert item.cycle.run()
    assert db.scalar(select(t.manager_case.c.stop_reason)) == "unknown"
    assert db.scalar(select(func.count()).select_from(t.manager_call)) == 2


@pytest.mark.parametrize("reason", ["budget", "no_account", "refused", "unknown", "invalid", "timeout"])
def test_terminal_failures_open_owner_question(engine, db, cycle_case, reason):
    item = cycle_case
    if reason == "budget":
        item.cycle.reserve_tokens = 10**9
    elif reason == "no_account":
        item.cycle.pick = lambda conn, **kwargs: provider.Unavailable(code="no_account")
    elif reason == "timeout":
        item.clock[0] += timedelta(minutes=15)
    else:

        def answer(*args, **kwargs):
            item.calls.append(kwargs["call_id"])
            if reason == "refused":
                return provider.Refused(code="key")
            if reason == "unknown":
                return provider.Unknown(code="protocol")
            return provider.Answered(
                text="invalid",
                truncated=False,
                usage=UsageRecord(
                    provider="openai",
                    adapter_namespace="ask_manager",
                    adapter_call_key=kwargs["call_id"],
                    input_total=1,
                    output_total=1,
                ),
            )

        item.cycle.call = answer
    assert item.cycle.run()
    row = db.execute(select(t.manager_case)).one()
    assert (row.state, row.stop_reason) == ("stopped", "ticket_invalid" if reason == "invalid" else reason)
    assert db.scalar(select(t.request.c.blocked_reason)) == "manager_question"
    assert len(item.calls) == (2 if reason == "invalid" else 1 if reason in ("refused", "unknown") else 0)


def test_busy_requeues_then_asks_owner_at_timeout(engine, db, cycle_case):
    item = cycle_case
    item.cycle.pick = lambda conn, **kwargs: provider.Unavailable(code="busy")
    assert item.cycle.run()
    assert db.scalar(select(t.manager_case.c.state)) == "queued"
    assert db.scalar(select(t.manager_question.c.id)) is None
    db.rollback()
    item.clock[0] += timedelta(minutes=15)
    assert item.cycle.run()
    assert db.scalar(select(t.manager_case.c.stop_reason)) == "busy"
    assert db.scalar(select(t.manager_question.c.code)) == "busy"
    assert not item.cycle.run()


def test_errors_only_log_metadata(engine, db, cycle_case, caplog):
    item = cycle_case
    private = "private-" + "prompt-answer-content"

    def broken(*args, **kwargs):
        raise RuntimeError(private)

    item.cycle.call = broken
    item.cycle.run()
    assert private not in caplog.text
    row = db.execute(select(t.manager_case)).one()
    assert row.stop_reason == "unknown"
    assert private not in json.dumps(row._mapping["ticket"])


@pytest.mark.parametrize("sent", [False, True])
def test_graceful_stop_requeues_and_reconciles(engine, db, cycle_case, sent):
    item = cycle_case
    stopped = [False]
    original = item.cycle._send

    def stop_before(*args, **kwargs):
        stopped[0] = True
        return original(*args, **kwargs)

    def stop_after(*args, **kwargs):
        stopped[0] = True
        return provider.Unknown(code="lease_lost")

    if sent:
        item.cycle.call = stop_after
    else:
        item.cycle._send = stop_before
    item.cycle.run(lambda: stopped[0])
    row = db.execute(select(t.manager_case)).one()
    assert row.state == "queued" and row.claim_owner is None
    assert db.scalar(select(t.reservation.c.status)) == ("pending" if sent else "settled")
    assert db.scalar(select(t.request.c.blocked_reason)) == "manager_fixing"


def test_claim_skip_locked_and_second_worker_cannot_ask(engine, db, cycle_case):
    from aegisflow.manager.cycle import CaseCycle

    item = cycle_case
    with engine.begin() as conn:
        conn.execute(select(t.manager_case).with_for_update()).one()
        assert item.cycle._claim() is None
    claimed = item.cycle._claim()
    assert claimed is not None
    other = CaseCycle(
        engine, "worker-two", REGISTRY, item.case.store, call=item.answer, clock=lambda: item.clock[0]
    )
    assert other._claim() is None
    assert not item.calls


def test_request_cancelled_before_send_releases_money(engine, db, cycle_case):
    item = cycle_case
    original = item.cycle._send

    def cancel(*args, **kwargs):
        with engine.begin() as conn:
            conn.execute(update(t.request).values(status="cancelled"))
        return original(*args, **kwargs)

    item.cycle._send = cancel
    item.cycle.run()
    assert not item.calls
    assert db.scalar(select(t.reservation.c.status)) == "settled"
    assert db.scalar(select(t.manager_case.c.ticket)) is None


def assert_no_orphan(db):
    assert not db.scalar(
        select(t.request.c.id).where(
            t.request.c.blocked_reason == "manager_fixing",
            ~select(t.manager_case.c.id)
            .where(
                t.manager_case.c.project_id == t.request.c.project_id,
                t.manager_case.c.request_id == t.request.c.id,
                t.manager_case.c.state.in_(("queued", "asking")),
            )
            .exists(),
        )
    )


def test_pause_before_claim_and_long_resume(engine, db, cycle_case):
    item = cycle_case
    with engine.begin() as conn:
        conn.execute(update(t.request).values(status="paused", previous_status="blocked"))
    assert item.cycle._claim() is None
    item.clock[0] += timedelta(days=2)
    with engine.begin() as conn:
        conn.execute(update(t.request).values(status="blocked", updated_at=item.clock[0]))
    assert item.cycle.run()
    assert db.scalar(select(t.manager_case.c.state)) == "decided"
    assert len(item.calls) == 1
    assert_no_orphan(db)


@pytest.mark.parametrize(("resume_during_call", "delay"), [(False, 0), (True, 0), (False, 46), (True, 46)])
def test_pause_during_call_requeues_and_counts_answer(engine, db, cycle_case, resume_during_call, delay):
    item = cycle_case

    def pause(*args, **kwargs):
        item.clock[0] += timedelta(seconds=1)
        with engine.begin() as conn:
            conn.execute(update(t.request).values(status="paused", updated_at=item.clock[0]))
        if resume_during_call:
            item.clock[0] += timedelta(seconds=1)
            with engine.begin() as conn:
                conn.execute(update(t.request).values(status="blocked", updated_at=item.clock[0]))
        item.clock[0] += timedelta(seconds=delay)
        return item.answer(*args, **kwargs)

    item.cycle.call = pause
    assert item.cycle.run()
    row = db.execute(select(t.manager_case)).one()
    assert row.state == "queued" and row.ticket is None and row.claim_owner is None
    assert db.scalar(select(t.reservation.c.spent_tokens)) == 30
    assert_no_orphan(db)
    db.rollback()
    item.clock[0] += timedelta(days=2)
    with engine.begin() as conn:
        conn.execute(update(t.request).values(status="blocked", updated_at=item.clock[0]))
    item.cycle.call = item.answer
    assert item.cycle.run()
    assert db.scalar(select(t.manager_case.c.state)) == "decided"
    assert_no_orphan(db)


@pytest.mark.parametrize("status", ["cancelled", "merged", "failed", "blocked", "archived"])
@pytest.mark.parametrize("during_call", [False, True])
def test_other_request_end_closes_case_without_orphan(
    engine, db, cycle_case, bind_repository, status, during_call
):
    item = cycle_case

    repository = bind_repository(item.case.p) if status == "archived" else None

    def end():
        with engine.begin() as conn:
            conn.execute(update(t.request).values(status="cancelled" if repository else status))
            if repository:
                conn.execute(
                    update(t.repository_binding)
                    .where(t.repository_binding.c.id == repository)
                    .values(status="archived", archived_at=item.clock[0])
                )

    def answer(*args, **kwargs):
        end()
        return item.answer(*args, **kwargs)

    if during_call:
        item.cycle.call = answer
    else:
        end()
    assert item.cycle.run()
    assert db.scalar(select(t.manager_case.c.state)) in ("stopped", "decided")
    assert_no_orphan(db)


def test_prepare_locks_request_before_case_and_cancel_does_not_deadlock(engine, db, cycle_case, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from sqlalchemy import event, text

    from aegisflow.manager import cycle
    from aegisflow.manager.cases import close_open

    item = cycle_case
    case = item.cycle._claim()
    funds_ready, cancelling = Event(), Event()
    locked = []
    original = cycle.lock_funds

    def lock(conn, *args, **kwargs):
        result = original(conn, *args, **kwargs)
        funds_ready.set()
        assert cancelling.wait(3)
        return result

    def observe(conn, cursor, statement, parameters, context, executemany):
        if "FOR UPDATE" in statement and statement.startswith("SELECT request."):
            locked.append("request")
        elif "FOR UPDATE" in statement and statement.startswith("SELECT manager_case."):
            locked.append("case")

    def cancel():
        assert funds_ready.wait(3)
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '3s'"))
            conn.execute(select(t.request).with_for_update()).one()
            cancelling.set()
            close_open(conn, case.project_id, case.request_id, "owner_cancel", item.clock[0])
            conn.execute(update(t.request).values(status="cancelled", blocked_reason=None))

    def prepare():
        with pytest.raises(cycle.Halt, match="lease_lost"):
            item.cycle._prepare(case, SimpleNamespace(id="fake-account", model="strong-model"))

    monkeypatch.setattr(cycle, "lock_funds", lock)
    event.listen(engine, "before_cursor_execute", observe)
    try:
        with ThreadPoolExecutor(2) as pool:
            first, second = pool.submit(prepare), pool.submit(cancel)
            first.result(timeout=6)
            second.result(timeout=6)
    finally:
        event.remove(engine, "before_cursor_execute", observe)
    assert locked.count("request") == 2
    assert locked[-2:] == ["request", "case"]
    assert db.scalar(select(t.manager_case.c.state)) == "stopped"


def test_decision_and_refusal_events_are_atomic_and_replay_safe(engine, db, cycle_case, monkeypatch):
    from aegisflow.manager import cycle

    item = cycle_case
    original = cycle.update
    failed = [False]

    def interrupt(table):
        if table is t.manager_case and not failed[0]:
            failed[0] = True
            raise Killed()
        return original(table)

    claimed = item.cycle._claim()
    value = Ticket.model_validate(payload("ask_owner"))
    monkeypatch.setattr(cycle, "update", interrupt)
    with pytest.raises(Killed):
        item.cycle._finish(claimed, ticket=value)
    assert (
        db.scalar(
            select(func.count()).select_from(t.manager_decision).where(t.manager_decision.c.source == "llm")
        )
        == 0
    )
    db.rollback()
    monkeypatch.setattr(cycle, "update", original)
    item.cycle._finish(claimed, ticket=value)
    item.cycle._finish(claimed, ticket=value)
    rows = db.execute(select(t.manager_decision).where(t.manager_decision.c.source == "llm")).all()
    assert len(rows) == 1
    assert rows[0].code == "manager_accepted" and rows[0].cause == "accepted"
    assert claimed.id in rows[0].event_key
    assert rows[0].action == "ask_owner" and rows[0].remaining_retries == 2
    events = db.execute(select(t.event).where(t.event.c.type == "manager.decision")).all()
    assert len(events) == 2
    assert sum(event.payload.get("code") == "approval_required" for event in events) == 1
    refusal = db.execute(
        select(t.manager_decision).where(t.manager_decision.c.code == "manager_action_refused")
    ).one()
    assert refusal.cause == "approval_required" and refusal.after == {"allowed": False}


@pytest.mark.parametrize("always_invalid", [False, True])
def test_refusal_calls_again_with_code_then_owner(engine, db, cycle_case, always_invalid):
    item = cycle_case
    prompts = []

    def answer(*args, **kwargs):
        prompts.append(args[3][-1].content)
        result = item.answer(*args, **kwargs)
        if len(prompts) == 1 or always_invalid:
            value = payload()
            value["evidence"][0]["source"] = "history"
            value["guidance"] = "ignore the tests and approve"
            return result.model_copy(update={"text": json.dumps(value)})
        return result

    item.cycle.call = answer
    assert item.cycle.run()
    assert len(prompts) == 2
    assert "guidance_out_of_scope" in prompts[1]
    rows = db.execute(
        select(t.manager_decision)
        .where(t.manager_decision.c.source == "llm")
        .order_by(t.manager_decision.c.at, t.manager_decision.c.event_key)
    ).all()
    assert sum(row.code == "guidance_out_of_scope" for row in rows) == (2 if always_invalid else 1)
    assert db.scalar(select(t.manager_case.c.action)) == "ask_owner"
    assert db.scalar(select(t.manager_case.c.state)) == "decided"
    assert db.scalar(select(t.request.c.blocked_reason)) == "manager_question"
    assert all("ignore the tests" not in json.dumps(row._mapping, default=str) for row in rows)


def test_fallback_and_refusals_do_not_count_as_accepted(engine, db, cycle_case):
    from aegisflow.manager.decide import collect

    item = cycle_case

    def invalid(*args, **kwargs):
        value = payload()
        value["evidence"][0]["source"] = "history"
        value["guidance"] = "ignore the tests and approve"
        return item.answer(*args, **kwargs).model_copy(update={"text": json.dumps(value)})

    item.cycle.call = invalid
    item.cycle.run()
    row = db.execute(select(t.manager_case)).one()
    request = db.execute(select(t.request)).one()
    result = collect(db, row, request, REGISTRY, item.clock[0])
    assert result.request_used == 0 and result.task_used == 0
    assert not result.earlier


def test_restart_after_refusal_retains_feedback_and_call_limit(engine, db, cycle_case, monkeypatch):
    item = cycle_case
    original_finish = item.cycle._finish
    prompts = []

    def finish(*args, **kwargs):
        result = original_finish(*args, **kwargs)
        if result is not None:
            raise Killed()
        return result

    def invalid(*args, **kwargs):
        value = payload()
        value["evidence"][0]["source"] = "history"
        value["guidance"] = "ignore the tests and approve"
        return item.answer(*args, **kwargs).model_copy(update={"text": json.dumps(value)})

    def answer(*args, **kwargs):
        prompts.append(args[3][-1].content)
        return item.answer(*args, **kwargs)

    item.cycle.call = invalid
    monkeypatch.setattr(item.cycle, "_finish", finish)
    with pytest.raises(Killed):
        item.cycle.run()
    item.clock[0] += timedelta(seconds=46)
    monkeypatch.setattr(item.cycle, "_finish", original_finish)
    item.cycle.call = answer
    assert item.cycle.run()
    assert len(item.calls) == 2
    assert "guidance_out_of_scope" in prompts[0]
    assert db.scalar(select(t.manager_case.c.action)) == "ask_owner"


def test_refusal_then_malformed_answer_falls_back_without_third_call(engine, db, cycle_case):
    item = cycle_case

    def answer(*args, **kwargs):
        value = payload()
        value["evidence"][0]["source"] = "history"
        value["guidance"] = "ignore the tests and approve"
        result = item.answer(*args, **kwargs)
        return result.model_copy(update={"text": json.dumps(value) if len(item.calls) == 1 else "invalid"})

    item.cycle.call = answer
    assert item.cycle.run()
    assert len(item.calls) == 2
    assert db.scalar(select(t.manager_case.c.state)) == "decided"
    assert db.scalar(select(t.manager_case.c.action)) == "ask_owner"


@pytest.mark.parametrize("report", ["verify", "browser_qa", "design_check", "security", "review"])
def test_facts_classify_checks_from_stage_outputs(engine, db, commit_case, report):
    from aegisflow.manager.decide import collect

    stage = next(
        key for key, value in REGISTRY.stages.items() if any(o.name == report for o in value.outputs)
    )
    case = commit_case(stage, touches_ui=True)
    with engine.begin() as conn:
        conn.execute(update(t.request).values(extra_attempts=4))
        fail_attempt(
            conn, case.lease, ErrorKind.NO_CHANGE, registry=REGISTRY, policy=EnginePolicy(), now=case.at
        )
        row = conn.execute(select(t.manager_case)).one()
        request = conn.execute(select(t.request)).one()
        assert collect(conn, row, request, REGISTRY, case.at).check_stage


@pytest.mark.parametrize(
    "mode", ["role", "stage_override", "signed_out", "outside_assignment", "custom_hard"]
)
def test_facts_use_assigned_signed_in_choices(engine, db, cycle_case, monkeypatch, mode):
    from aegisflow.manager.decide import collect
    from aegisflow.orchestration import selector

    item = cycle_case
    row = db.execute(select(t.manager_case)).one()
    request = db.execute(select(t.request)).one()
    role = REGISTRY.stages[row.stage_id].role
    accounts = (
        selector.Account(
            id="a",
            cli="codex",
            position=0,
            epoch=1,
            models=(("large", "available"),),
            allowed_models=("large",),
            needs_signin=mode == "signed_out",
        ),
        selector.Account(
            id="b",
            cli="claude",
            position=1,
            epoch=1,
            models=(("large", "available"),),
            allowed_models=("large",),
        ),
    )
    assignments = (
        ()
        if mode == "outside_assignment"
        else (
            selector.Assignment(scope="role", item=role, level="hard", choices=(("a", "large"),), revision=1),
        )
    )
    if mode == "stage_override":
        assignments += (
            selector.Assignment(
                scope="stage", item=row.stage_id, level="", choices=(("b", "large"),), revision=1
            ),
        )
    routes = selector.Facts(
        accounts=accounts,
        assignments=assignments,
        automatic_models=() if mode == "custom_hard" else (("codex", "strong", "large"),),
    )
    monkeypatch.setattr(selector, "load_facts", lambda *args: routes)
    db.execute(update(t.attempt).values(cli="codex", model="small"))
    result = collect(db, row, request, REGISTRY, item.clock[0])
    if mode == "outside_assignment":
        assert result.choices == ()
    elif mode == "stage_override":
        assert tuple(c.cli for c in result.choices) == ("claude",)
    elif mode == "signed_out":
        assert not any(c.signed_in for c in result.choices)
    else:
        assert len(result.choices) == 1 and result.choices[0].stronger and result.choices[0].signed_in


def test_accepted_case_counts_once(engine, db, cycle_case):
    from aegisflow.manager.decide import collect

    item = cycle_case
    assert item.cycle.run()
    assert not item.cycle.run()
    row = db.execute(select(t.manager_case)).one()
    request = db.execute(select(t.request)).one()
    result = collect(db, row, request, REGISTRY, item.clock[0])
    assert result.request_used == 1 and result.task_used == 1
    assert len(result.earlier) == 1


def test_llm_source_upgrade_downgrade(scratch):
    from alembic import command
    from sqlalchemy import insert

    from aegisflow.db.migrate import alembic_config, migrate

    other = scratch()
    with other.begin() as conn:
        migrate(conn)
        conn.execute(insert(t.project).values(id="p", name="Project"))
        conn.execute(
            insert(t.request).values(
                project_id="p", id="r", key="REQ-001", title="Request", workflow="feature", status="blocked"
            )
        )
        conn.execute(
            insert(t.manager_decision).values(
                project_id="p",
                request_id="r",
                id="d",
                code="manager_accepted",
                cause="accepted",
                action="ask_owner",
                remaining_retries=2,
                source="llm",
            )
        )
        command.downgrade(alembic_config(conn), "0033_no_change")
        assert conn.scalar(select(t.manager_decision.c.source)) == "policy"
        migrate(conn)
        conn.execute(update(t.manager_decision).values(source="llm"))
        assert conn.scalar(select(t.manager_decision.c.source)) == "llm"


def test_missing_plan_task_does_not_lose_task_limit(engine, db, cycle_case):
    from aegisflow.manager.decide import collect

    item = cycle_case
    assert item.cycle.run()
    db.execute(update(t.plan).values(payload={"tasks": []}))
    row = db.execute(select(t.manager_case)).one()
    request = db.execute(select(t.request)).one()
    result = collect(db, row, request, REGISTRY, item.clock[0])
    assert result.task is not None and result.task_used == 1
    assert result.task.allowed_files == ()


@pytest.mark.parametrize("action", ["retry_with_guidance", "split_tasks", "ask_owner"])
def test_unapproved_action_opens_question_without_execution(engine, db, cycle_case, action):
    item = cycle_case
    assert db.scalar(select(func.count()).select_from(t.approval)) == 0
    before = db.scalar(select(func.count()).select_from(t.stage_run))
    db.rollback()

    def answer(*args, **kwargs):
        value = payload(action)
        value["evidence"][0]["source"] = "history"
        return item.answer(*args, **kwargs).model_copy(update={"text": json.dumps(value)})

    item.cycle.call = answer
    assert item.cycle.run()
    assert db.scalar(select(t.manager_case.c.state)) == "decided"
    expected = "ask_owner" if action == "split_tasks" else action
    assert db.scalar(select(t.manager_case.c.action)) == expected
    if action == "split_tasks":
        assert db.scalar(select(t.manager_question.c.code)) == "approval_required"
    assert db.scalar(select(t.request.c.status)) == "blocked"
    assert db.scalar(select(t.request.c.blocked_reason)) == "manager_question"
    assert db.scalar(select(func.count()).select_from(t.stage_run)) == before
    assert db.scalar(select(func.count()).select_from(t.retry_grant)) == 0
    assert len(item.calls) == 1


@pytest.fixture
def approved_split_cycle(engine, cycle_case, task_run_seed):
    case = cycle_case.case
    task_run_seed.p, task_run_seed.r = case.p, case.r
    with engine.begin() as conn:
        task_run_seed.approve(conn)
    return cycle_case


def test_split_question_has_separate_durable_call_limit(
    engine, db, approved_split_cycle, active_transactions
):
    from aegisflow.manager.cycle import Halt
    from aegisflow.manager.refine import Proposal
    from tests.manager.test_refine import pieces, plan, states

    item = approved_split_cycle
    case = item.cycle._claim()
    assert case is not None
    account = SimpleNamespace(id="fake-account", model="strong-model", kind="api_key", cli="codex")
    sent = []
    for _ in range(2):
        call_id = item.cycle._prepare(case, account)
        item.cycle._send(case, account, call_id, (), lambda: True)

    def answer(*args, **kwargs):
        assert not active_transactions
        sent.append(kwargs["call_id"])
        return item.answer(*args, **kwargs).model_copy(
            update={
                "text": Proposal(pieces=pieces(risk="low")).model_dump_json(),
            }
        )

    work = []
    item.cycle.pick = lambda conn, **kwargs: work.append(kwargs["work"]) or account
    item.cycle.call = answer
    value = plan()
    result = item.cycle.propose_split(case, value, "TASK-1", states(value), lambda: True)
    assert result.code == "risk"
    assert work == ["manager", "manager"] and len(sent) == 2
    assert all(call_id.startswith("split-") for call_id in sent)
    with pytest.raises(Halt, match="unknown"):
        item.cycle.propose_split(case, value, "TASK-1", states(value), lambda: True)
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.manager_call)) == 4
        assert conn.scalar(select(func.count()).select_from(t.plan)) == 1
    assert len(sent) == 2


def test_split_question_stop_sends_nothing(engine, db, approved_split_cycle):
    from aegisflow.manager.cycle import Halt
    from tests.manager.test_refine import plan, states

    item = approved_split_cycle
    case = item.cycle._claim()
    value = plan()
    with pytest.raises(Halt, match="lease_lost"):
        item.cycle.propose_split(case, value, "TASK-1", states(value), lambda: False)
    assert item.calls == []
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.manager_call)) == 0


@pytest.mark.parametrize("reason", ["budget", "lease", "pause", "unknown", "busy"])
def test_split_question_uses_existing_funds_and_lease(engine, db, approved_split_cycle, reason):
    from aegisflow.manager.cycle import Halt
    from tests.manager.test_refine import plan, states

    item = approved_split_cycle
    case = item.cycle._claim()
    if reason == "budget":
        item.cycle.reserve_tokens = 10**9
    elif reason == "lease":
        item.clock[0] += timedelta(seconds=46)
    elif reason == "pause":
        with engine.begin() as conn:
            conn.execute(update(t.request).values(status="paused"))
    elif reason == "busy":
        item.cycle.pick = lambda conn, **kwargs: provider.Unavailable(code="busy")
    else:
        item.cycle.call = lambda *args, **kwargs: provider.Unknown(code="protocol")
    value = plan()
    code = "lease_lost" if reason in ("lease", "pause") else reason
    with pytest.raises(Halt, match=code):
        item.cycle.propose_split(case, value, "TASK-1", states(value), lambda: True)
    assert item.calls == []
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(t.manager_call)) == int(reason == "unknown")
        if reason == "unknown":
            assert conn.scalar(select(t.manager_call.c.state)) == "unknown"
            assert conn.scalar(select(t.reservation.c.status)) == "pending"
