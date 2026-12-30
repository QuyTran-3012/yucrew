"""Cùng vòng hỏi, nguồn và ledger cho hai loại tài khoản."""

import json
from contextlib import contextmanager
from functools import partial
from threading import Event
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, update

from aegisflow.ask_manager import jobs, provider
from aegisflow.ask_manager.model_loop import Answerer
from aegisflow.db import tables as t
from aegisflow.orchestration.selector import load_facts
from aegisflow.runtime import cli_check
from aegisflow.runtime.controller import CliOutcome
from aegisflow.runtime.docker import Docker
from aegisflow.runtime.profiles import BinaryIdentity
from aegisflow.runtime.spool import SpoolHeader, SpoolWriter
from aegisflow.usage.policy import BudgetPolicy
from tests.ask_manager.test_jobs import question as question
from tests.ask_manager.test_model_loop import ANSWER, TOOLS
from tests.ask_manager.test_model_loop import setup as setup
from tests.runtime.test_cli_answer import events
from tests.usage import NOW


def run(engine, setup, call, still_mine=lambda: True):
    _, claimed, context = setup
    Answerer(
        engine,
        context,
        context.data_dir,
        {cli: {tier: tier for tier in ("cheap", "strong")} for cli in ("claude", "codex")},
        BudgetPolicy(),
        call=call,
        clock=lambda: NOW,
    )(claimed, still_mine)
    with engine.connect() as conn:
        return conn.execute(select(t.ask_question).where(t.ask_question.c.id == claimed.id)).one()


@pytest.fixture(params=("claude", "codex"))
def cli_work(engine, setup, request, monkeypatch):
    cli = request.param
    kind = "claude_login" if cli == "claude" else "chatgpt"
    with engine.begin() as conn:
        conn.execute(
            update(t.runtime_account).values(provider="anthropic" if cli == "claude" else "openai", kind=kind)
        )
    state = {"cli": cli, "calls": 0, "text": ANSWER, "hook": lambda **kw: None}

    @contextmanager
    def loan(*a, **kw):
        state["loan"] = SimpleNamespace(run_id=a[2], kind=kind)
        yield state["loan"]

    @contextmanager
    def network(*a):
        yield SimpleNamespace(internal="test", proxy_url=None)

    def fake_cli(docker, session, broker, **kw):
        state["calls"] += 1
        assert session.credential == kind
        assert kw["loan"] is state["loan"]
        with engine.connect() as conn:
            facts = load_facts(conn, NOW)
            assert facts.accounts[0].running_count == 1
            assert conn.scalar(select(t.ask_call.c.send_state)) == "sent"
        state["hook"](**kw)
        spool = session.run_path.parent / "state" / "run.spool"
        spool.parent.mkdir(parents=True)
        writer = SpoolWriter(spool, SpoolHeader(session.attempt_id, 1, 1, "test"), max_bytes=2**20)
        writer.append(
            "stdout", ("\n".join(json.dumps(e) for e in events(cli, state["text"])) + "\n").encode()
        )
        return CliOutcome(
            exit_code=0,
            reason="stopped" if kw["stop"].is_set() else "exited",
            extinction=state.get("extinction", "confirmed"),
            spool_path=spool,
            home_path=spool.parent,
        )

    monkeypatch.setattr("aegisflow.runtime.login.borrow_login", loan)
    monkeypatch.setattr(cli_check, "_network", network)
    monkeypatch.setattr(cli_check, "run_cli", fake_cli)
    monkeypatch.setattr(cli_check, "cleanup_run", lambda *a: None)
    binary = BinaryIdentity(
        path="/fake", sha256="a" * 64, version="2.1.332" if cli == "claude" else "0.171.0"
    )
    send = partial(provider.call, docker=Docker("test"), binaries={cli: lambda: binary})

    def call(*a, **kw):
        response = send(*a, **kw)
        state["code"] = getattr(response, "code", type(response).__name__)
        return response

    return state, call


def test_cli_question_uses_same_loop_and_settles(engine, setup, cli_work):
    state, call = cli_work
    row = run(engine, setup, call)
    assert row.state == "done" and row.answer["blocks"][0]["text"] == "No data", (row.reason, state["code"])
    assert state["calls"] == 1
    with engine.connect() as conn:
        receipt = conn.execute(select(t.ask_call)).one()
        assert receipt.send_state == "answered" and receipt.status == "settled"
        assert receipt.usage["cli"] in ("claude", "codex")
        assert load_facts(conn, NOW).accounts[0].running_count == 0


def test_cli_cancel_stops_box_and_marks_unknown(engine, setup, cli_work):
    state, call = cli_work

    def cancel(**kw):
        with engine.begin() as conn:
            assert jobs.cancel(conn, setup[1].id, now=NOW)
        assert kw["stop"].wait(2)

    state["hook"] = cancel

    def mine():
        with engine.begin() as conn:
            return jobs.renew(conn, setup[1], now=NOW)

    row = run(engine, setup, call, still_mine=mine)
    assert row.state == "cancelled" and state["calls"] == 1
    assert jobs.claim(engine, "other", now=NOW) is None
    with engine.connect() as conn:
        assert conn.execute(select(t.ask_call.c.send_state, t.ask_call.c.status)).one() == (
            "unknown",
            "pending",
        )


def test_cli_worker_stops_no_second_paid_call(engine, setup, cli_work):
    state, call = cli_work
    stopped = Event()

    def stop(**kw):
        stopped.set()
        assert kw["stop"].wait(2)

    state["hook"] = stop
    row = run(engine, setup, call, still_mine=lambda: not stopped.is_set())
    assert row.state == "running" and state["calls"] == 1
    from datetime import timedelta

    assert jobs.recover(engine, now=NOW + timedelta(seconds=31)) == 1
    assert jobs.claim(engine, "other", now=NOW + timedelta(seconds=31)) is None
    with engine.connect() as conn:
        assert conn.execute(select(t.ask_call.c.send_state, t.ask_call.c.status)).one() == (
            "unknown",
            "pending",
        )


def test_cli_global_slot_does_not_send_second_call(engine, setup, cli_work):
    state, call = cli_work

    def second(**kw):
        result = call(
            engine,
            setup[2].data_dir,
            provider.Picked(
                id="api",
                cli=state["cli"],
                kind="claude_login" if state["cli"] == "claude" else "chatgpt",
                position=0,
                epoch=1,
                model="cheap",
            ),
            (),
            output_tokens=10,
            call_id="second",
            still_mine=lambda: True,
            now=NOW,
        )
        assert result == provider.NotSent(code="busy")

    state["hook"] = second
    assert run(engine, setup, call).state == "done"
    assert state["calls"] == 1


@pytest.mark.parametrize("before_save", (False, True))
def test_cli_withdrawal_between_readings(engine, setup, cli_work, before_save):
    state, call = cli_work
    state["text"] = ANSWER if before_save else TOOLS

    def withdraw(**kw):
        with engine.begin() as conn:
            conn.execute(delete(t.project_member).where(t.project_member.c.project_id == setup[0]))

    state["hook"] = withdraw
    row = run(engine, setup, call)
    assert row.reason == "source_withdrawn" and row.answer is None
    assert state["calls"] == 1


def test_cli_account_changed_after_borrow_is_not_sent(engine, setup, cli_work, monkeypatch):
    state, call = cli_work

    @contextmanager
    def changed(*a, **kw):
        with engine.begin() as conn:
            conn.execute(update(t.runtime_account).values(enabled=False))
        yield SimpleNamespace(run_id=a[2])

    monkeypatch.setattr("aegisflow.runtime.login.borrow_login", changed)
    row = run(engine, setup, call)
    assert row.state == "failed" and state["calls"] == 0
    assert state["code"] == "account_changed"


def test_cli_busy_keeps_question_and_rechecks_permission(engine, setup, cli_work):
    state, send = cli_work
    attempted = []

    def call(*a, **kw):
        attempted.append(1)
        if len(attempted) == 1:
            with engine.begin() as conn:
                conn.execute(delete(t.project_member).where(t.project_member.c.project_id == setup[0]))
            return provider.NotSent(code="busy")
        return send(*a, **kw)

    row = run(engine, setup, call)
    assert row.reason == "source_withdrawn" and state["calls"] == 0
    assert len(attempted) == 1


def test_cli_two_questions_wait_for_existing_cycle(engine, setup, cli_work, question):
    state, call = cli_work
    question("second")

    def competing(**kw):
        assert jobs.claim(engine, "other", now=NOW) is None
        with engine.begin() as conn:
            assert jobs.renew(conn, setup[1], now=NOW)

    state["hook"] = competing
    assert run(engine, setup, call).state == "done"
    next_question = jobs.claim(engine, "other", now=NOW)
    assert next_question is not None and next_question.id == "second"
    assert state["calls"] == 1


def test_cli_week_report_uses_report_assignment(engine, owner, setup, cli_work):
    from sqlalchemy import insert

    from aegisflow.ask_manager import reports

    state, call = cli_work
    with engine.begin() as conn:
        assert jobs.cancel(conn, setup[1].id, now=NOW)
        reports.create(
            conn,
            owner,
            "d" * 64,
            kind="week",
            project_id=setup[0],
            request_key=None,
            language="en",
            today=NOW.date(),
            now=NOW,
        )
        conn.execute(
            insert(t.assignment).values(
                scope="work",
                item="report",
                level="",
                revision=1,
                choices=[{"account_id": "api", "model": "strong"}],
                changed_by=owner,
            )
        )
    claimed = jobs.claim(engine, "report", now=NOW)
    assert claimed is not None
    row = run(engine, (setup[0], claimed, setup[2]), call)
    assert row.state == "done" and row.model == "strong"
    assert state["calls"] == 1


def test_zero_token_quick_with_cli_never_calls_model(client, signed_in, engine, cli_work):
    from uuid import uuid4

    state, _ = cli_work
    response = client.post(
        "/api/v1/ask-manager/quick",
        json={"name": "running", "projectId": None, "conversationId": None, "language": "en"},
        headers=signed_in | {"Idempotency-Key": uuid4().hex},
    )
    assert response.status_code == 200
    assert state["calls"] == 0
    with engine.connect() as conn:
        assert conn.execute(select(t.ask_call)).all() == []


def test_busy_cli_retries_same_held_call(engine, setup, cli_work):
    state, send = cli_work
    attempts = []

    def call(*a, **kw):
        attempts.append(kw["call_id"])
        if len(attempts) == 1:
            return provider.NotSent(code="busy")
        with engine.connect() as conn:
            question = conn.execute(select(t.ask_question).where(t.ask_question.c.id == setup[1].id)).one()
            assert question.state == "running" and question.reason == "busy"
        return send(*a, **kw)

    assert run(engine, setup, call).state == "done"
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    assert state["calls"] == 1
    with engine.connect() as conn:
        assert len(conn.execute(select(t.ask_call)).all()) == 1


def test_busy_choice_retries_in_cycle_without_failing(engine, setup, cli_work, monkeypatch):
    state, call = cli_work
    original = provider.pick
    choices = []

    def pick(conn, *a, **kw):
        if "work" in kw:
            choices.append(1)
            if len(choices) == 1:
                return provider.Unavailable(code="busy")
            row = conn.execute(select(t.ask_question).where(t.ask_question.c.id == setup[1].id)).one()
            assert row.state == "running" and row.reason == "busy" and row.lease_expires_at is not None
        return original(conn, *a, **kw)

    monkeypatch.setattr(provider, "pick", pick)
    assert run(engine, setup, call).state == "done"
    assert len(choices) == 2 and state["calls"] == 1


def test_uncertain_box_blocks_a_second_cli_answer(engine, setup, cli_work):
    state, call = cli_work
    state["extinction"] = "unknown"
    row = run(engine, setup, call)
    assert row.state == "failed" and row.reason == "provider_unclear"
    account = provider.Picked(
        id="api",
        cli=state["cli"],
        kind="claude_login" if state["cli"] == "claude" else "chatgpt",
        position=0,
        epoch=1,
        model="cheap",
    )
    result = call(
        engine,
        setup[2].data_dir,
        account,
        (),
        output_tokens=10,
        call_id="second",
        still_mine=lambda: True,
        now=NOW,
    )
    assert result == provider.NotSent(code="busy")
    assert state["calls"] == 1


@pytest.fixture
def direct_dispatch(engine, setup, cli_work, monkeypatch):
    from aegisflow.ask_manager import cli_dispatch

    state, _ = cli_work
    account = provider.Picked(
        id="api",
        cli=state["cli"],
        kind="claude_login" if state["cli"] == "claude" else "chatgpt",
        position=0,
        epoch=1,
        model="cheap",
    )
    calls = []

    @contextmanager
    def loan(*args, **kwargs):
        yield SimpleNamespace(run_id=args[2])

    def answer(*args, **kwargs):
        calls.append(kwargs["call_id"])
        return "sent"

    monkeypatch.setattr(cli_dispatch.login, "borrow_login", loan)
    monkeypatch.setattr(cli_dispatch.cli_answer, "answer", answer)

    def send(chosen=account, *, call_id="direct", still_mine=lambda: True):
        return cli_dispatch.dispatch(
            engine,
            setup[2].data_dir,
            chosen,
            (),
            output_tokens=10,
            call_id=call_id,
            still_mine=still_mine,
            docker=object(),
            binaries={account.cli: lambda: object()},
        )

    return account, calls, send


def test_dispatch_waiting_stage_is_scoped_to_account(engine, setup, direct_dispatch, make_request):
    from sqlalchemy import insert

    from tests.ask_manager.test_run_tools import REGISTRY

    account, calls, send = direct_dispatch
    project = setup[0]
    request = make_request(project)
    with engine.begin() as conn:
        conn.execute(
            insert(t.stage_run).values(
                project_id=project,
                id="waiting",
                request_id=request,
                stage_id=next(iter(REGISTRY.stages)),
                scope="request",
                revision=1,
                status="queued",
                reason="busy",
            )
        )
        conn.execute(
            insert(t.manager_decision).values(
                project_id=project,
                id="route",
                request_id=request,
                stage_run_id="waiting",
                code="busy",
                cause="route",
                action="wait",
                remaining_retries=0,
                after={"account_id": account.id},
            )
        )
    assert send() == provider.NotSent(code="busy")
    assert calls == []
    with engine.begin() as conn:
        conn.execute(update(t.manager_decision).values(after={"account_id": "another"}))
    assert send() == "sent"
    assert calls == ["direct"]


def test_dispatch_global_lock_across_accounts(engine, direct_dispatch, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from sqlalchemy import insert

    from aegisflow.ask_manager import cli_dispatch

    account, calls, send = direct_dispatch
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_account).values(
                id="other",
                provider="anthropic" if account.cli == "claude" else "openai",
                label="Other",
                status="active",
                kind=account.kind,
            )
        )
    entered, release = Event(), Event()

    def answer(*args, **kwargs):
        calls.append(kwargs["call_id"])
        if kwargs["call_id"] == "first":
            entered.set()
            assert release.wait(10)
        return "sent"

    monkeypatch.setattr(cli_dispatch.cli_answer, "answer", answer)
    other = account.model_copy(update={"id": "other"})
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(send, account, call_id="first")
        try:
            assert entered.wait(10)
            assert pool.submit(send, other, call_id="second").result(timeout=10) == provider.NotSent(
                code="busy"
            )
            assert calls == ["first"]
        finally:
            release.set()
        assert first.result(timeout=10) == "sent"
    assert send(other, call_id="third") == "sent"
    assert calls == ["first", "third"]


@pytest.mark.parametrize("change", ("disabled", "epoch"))
def test_dispatch_rechecks_account_after_borrow(engine, direct_dispatch, monkeypatch, change):
    from aegisflow.ask_manager import cli_dispatch

    account, calls, send = direct_dispatch

    @contextmanager
    def loan(*args, **kwargs):
        with engine.begin() as conn:
            conn.execute(
                update(t.runtime_account)
                .where(t.runtime_account.c.id == account.id)
                .values(**({"enabled": False} if change == "disabled" else {"epoch": account.epoch + 1}))
            )
        yield SimpleNamespace(run_id=args[2])

    monkeypatch.setattr(cli_dispatch.login, "borrow_login", loan)
    assert send() == provider.NotSent(code="account_changed")
    assert calls == []


def test_dispatch_lost_lease_before_send(direct_dispatch):
    _, calls, send = direct_dispatch
    assert send(still_mine=lambda: False) == provider.NotSent(code="lease_lost")
    assert calls == []


def test_dispatch_leftover_marker_blocks_send(setup, direct_dispatch):
    from aegisflow.runtime.cli_answer import answer_id

    _, calls, send = direct_dispatch
    identifier = answer_id("old")
    root = setup[2].data_dir / "runtime"
    (root / "answer-slot").mkdir(parents=True)
    (root / "checks" / identifier).mkdir(parents=True)
    (root / "answer-slot" / identifier).touch()
    assert send() == provider.NotSent(code="busy")
    assert calls == []


def test_dispatch_stage_fills_account_limit(engine, setup, direct_dispatch, make_request):
    from sqlalchemy import insert

    from tests.ask_manager.test_run_tools import REGISTRY

    account, calls, send = direct_dispatch
    project = setup[0]
    request = make_request(project)
    with engine.begin() as conn:
        conn.execute(
            update(t.runtime_account).where(t.runtime_account.c.id == account.id).values(max_parallel=1)
        )
        conn.execute(
            insert(t.stage_run).values(
                project_id=project,
                id="running",
                request_id=request,
                stage_id=next(iter(REGISTRY.stages)),
                scope="request",
                revision=1,
                status="running",
            )
        )
        conn.execute(
            insert(t.attempt).values(
                project_id=project,
                id="attempt",
                stage_run_id="running",
                request_id=request,
                generation=1,
                policy_epoch=1,
                account_id=account.id,
                holds_write=True,
                account_epoch=1,
                cli=account.cli,
                model="cheap",
                route_reason="test",
                route_rule_version="test",
                lease_expires_at=NOW,
            )
        )
    assert send() == provider.NotSent(code="busy")
    assert calls == []
