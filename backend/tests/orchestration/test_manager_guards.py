"""Kiểm quyền Manager từ trạng thái PostgreSQL hiện hành."""

import pytest
from sqlalchemy import func, select, update

from aegisflow.db import tables as t
from aegisflow.manager.decide import Refused, collect, decide
from aegisflow.manager.ticket import Ticket
from aegisflow.orchestration import selector
from tests.manager.test_ticket import payload
from tests.orchestration.conftest import REGISTRY
from tests.orchestration.test_manager_action import action_seed  # noqa: F401
from tests.orchestration.test_manager_cycle import cycle_case  # noqa: F401
from tests.orchestration.test_manager_split import split_case  # noqa: F401


@pytest.mark.parametrize("action", ["stronger_model", "other_cli"])
@pytest.mark.parametrize("invalid", ["enabled", "needs_signin", "changing", "allowed_models", "available"])
def test_choice_requires_each_account_guard(db, cycle_case, monkeypatch, action, invalid):  # noqa: F811
    case = db.execute(select(t.manager_case)).one()
    request = db.execute(select(t.request)).one()
    role = REGISTRY.stages[case.stage_id].role
    values = {
        "enabled": True,
        "needs_signin": False,
        "changing": False,
        "allowed_models": ("large",),
        "models": (("large", "available"),),
    }
    values.update(
        {
            "enabled": {"enabled": False},
            "needs_signin": {"needs_signin": True},
            "changing": {"changing": True},
            "allowed_models": {"allowed_models": ()},
            "available": {"models": (("large", "unavailable"),)},
        }[invalid]
    )
    account = selector.Account(id="a", cli="claude", position=0, epoch=1, **values)
    routes = selector.Facts(
        accounts=(account,),
        assignments=(
            selector.Assignment(scope="role", item=role, level="hard", choices=(("a", "large"),), revision=1),
        ),
        automatic_models=(),
    )
    monkeypatch.setattr(selector, "load_facts", lambda *args: routes)
    monkeypatch.setattr(selector, "stronger_choice", lambda *args: True)
    db.execute(update(t.attempt).values(cli="codex", model="small"))
    facts = collect(db, case, request, REGISTRY, cycle_case.clock[0])
    result = decide(Ticket.model_validate(payload(action)), facts)
    assert result == Refused(code="no_choice")


def test_split_snapshot_requires_current_approval(db, action_seed):  # noqa: F811
    from aegisflow.manager.refine import Refused as SplitRefused
    from aegisflow.manager.split import snapshot

    action_seed()
    case = db.execute(select(t.manager_case)).one()
    assert not isinstance(snapshot(db, case), SplitRefused)
    db.execute(update(t.approval).values(active=False))
    assert snapshot(db, case) == SplitRefused(code="approval_required")


def _prior_case(conn, case, at):
    from datetime import timedelta
    from uuid import uuid4

    attempt = dict(conn.execute(select(t.attempt).where(t.attempt.c.id == case.attempt_id)).one()._mapping)
    attempt["id"] = uuid4().hex
    attempt["generation"] = (
        conn.scalar(
            select(func.max(t.attempt.c.generation)).where(t.attempt.c.stage_run_id == case.stage_run_id)
        )
        + 1
    )
    conn.execute(t.attempt.insert().values(**attempt))
    prior = dict(case._mapping)
    prior.update(
        id=uuid4().hex,
        attempt_id=attempt["id"],
        action="retry_with_guidance",
        created_at=at - timedelta(seconds=2),
    )
    conn.execute(t.manager_case.insert().values(**prior))
    return prior["id"]


@pytest.mark.parametrize(
    "action",
    [
        "retry_with_guidance",
        "stronger_model",
        "other_cli",
        "back_to_task",
        "split_tasks",
        "prepare_environment",
        "rerun_check",
        "ask_owner",
    ],
)
def test_execution_rechecks_decision_for_every_action(db, action_seed, monkeypatch, action):  # noqa: F811
    from types import SimpleNamespace

    from aegisflow.manager import carry_out as actions
    from aegisflow.manager import decide as decisions
    from aegisflow.manager.decide import Accepted, Choice, Task

    item = action_seed()
    ticket = Ticket.model_validate(payload(action))
    db.execute(update(t.request).values(status="blocked", blocked_reason="manager_fixing"))
    db.execute(update(t.manager_case).values(ticket=ticket.model_dump(mode="json"), action=action))
    case = db.execute(select(t.manager_case)).one()
    request = db.execute(select(t.request)).one()
    real_collect = decisions.collect

    def enriched(*args, **kwargs):
        facts = real_collect(*args, **kwargs)
        return facts.model_copy(
            update={
                "current_cli": "codex",
                "choices": (Choice(cli="claude", stronger=True, signed_in=True),),
                "task": Task(key="CURRENT", done=False, dependencies=("TASK-1",)),
                "tasks": (Task(key="TASK-1", done=True),),
                "check_stage": True,
            }
        )

    db.execute(
        t.safe_setting.insert().values(
            key="manager_fix", value={"perRequest": 1}, revision=1, changed_by="test"
        )
    )
    assert isinstance(
        decisions.decide(ticket, enriched(db, case, request, REGISTRY, item.case.at, exclude_current=True)),
        Accepted,
    )
    db.execute(
        update(t.manager_case)
        .where(t.manager_case.c.id == case.id)
        .values(state="decided", ended_at=item.case.at)
    )
    case = db.execute(select(t.manager_case)).one()
    _prior_case(db, case, item.case.at)
    monkeypatch.setattr(decisions, "collect", enriched)
    invoked = []
    monkeypatch.setitem(actions._HANDLERS, action, lambda *args, **kwargs: invoked.append(action))
    counts = tuple(
        db.scalar(select(func.count()).select_from(table)) for table in (t.retry_grant, t.stage_run, t.plan)
    )
    actions.carry_out(db, case, SimpleNamespace(action=action), request, item.case.at, REGISTRY)
    assert not invoked
    assert (
        db.scalar(select(t.manager_question.c.code).where(t.manager_question.c.closed_at.is_(None)))
        == "per_request"
    )
    assert (
        tuple(
            db.scalar(select(func.count()).select_from(table))
            for table in (t.retry_grant, t.stage_run, t.plan)
        )
        == counts
    )


def _accept_ticket(conn, item):
    conn.execute(
        update(t.manager_case).values(
            ticket=item.ticket.model_dump(mode="json"),
            action=item.ticket.action,
            state="decided",
            ended_at=item.case.at,
        )
    )


def _all_rows(conn):
    return {
        table.name: sorted(repr(dict(row._mapping)) for row in conn.execute(select(table)))
        for table in t.metadata.sorted_tables
    }


@pytest.mark.parametrize(
    "status,reason", [("running", "manager_fixing"), ("blocked", "manager_question"), ("merged", None)]
)
def test_carry_out_ignores_request_no_longer_waiting(db, action_seed, monkeypatch, status, reason):  # noqa: F811
    from types import SimpleNamespace

    from aegisflow.manager.carry_out import carry_out

    item = action_seed()
    _accept_ticket(db, item)
    db.execute(
        update(t.request).values(
            status=status,
            blocked_reason=reason,
            **(
                {"merge": {"state": "merged", "verification": "verified", "receipt": {"verified": True}}}
                if status == "merged"
                else {}
            ),
        )
    )
    case = db.execute(select(t.manager_case)).one()
    request = db.execute(select(t.request)).one()
    if status == "merged":
        from aegisflow.orchestration.schedule import after_merge

        assert after_merge(request)
    from aegisflow.manager import decide as decisions

    monkeypatch.setattr(decisions, "collect", lambda *args, **kwargs: pytest.fail("guard entered collect"))
    before = _all_rows(db)
    carry_out(db, case, SimpleNamespace(action="retry_with_guidance"), request, item.case.at, REGISTRY)
    assert _all_rows(db) == before


def test_carry_out_restores_original_when_switched_off(db, action_seed):  # noqa: F811
    from types import SimpleNamespace

    from aegisflow.manager.carry_out import carry_out

    item = action_seed()
    _accept_ticket(db, item)
    db.execute(update(t.request).values(status="blocked", blocked_reason="manager_fixing"))
    db.execute(
        t.safe_setting.insert().values(
            key="manager_fix", value={"enabled": False}, revision=1, changed_by="test"
        )
    )
    case = db.execute(select(t.manager_case)).one()
    request = db.execute(select(t.request)).one()
    runs = db.execute(select(t.stage_run)).all()
    carry_out(db, case, SimpleNamespace(action="retry_with_guidance"), request, item.case.at, REGISTRY)
    request = db.execute(select(t.request)).one()
    assert (request.status, request.blocked_reason) == (case.original_status, case.blocked_reason)
    assert db.execute(select(t.stage_run)).all() == runs
    assert db.execute(select(t.manager_question)).all() == []


def _add_unconfirmed(conn, item):
    conn.execute(
        t.runtime_profile.insert().values(
            id="guard-profile",
            cli="claude",
            cli_version="test",
            os="linux",
            backend="test",
            binary_sha256="a" * 64,
        )
    )
    conn.execute(
        t.runtime_attempt.insert().values(
            project_id=item.case.p,
            attempt_id=item.case.lease.attempt_id,
            profile_id="guard-profile",
            container_name="guard-test",
        )
    )


def _restart_inputs(db, item):
    from aegisflow.api.decisions import request_steps

    db.execute(update(t.request).values(status="blocked", blocked_reason="manager_fixing"))
    case = db.execute(select(t.manager_case)).one()
    request = db.execute(select(t.request)).one()
    steps = request_steps(db, REGISTRY, request)
    run = db.execute(select(t.stage_run).where(t.stage_run.c.id == case.stage_run_id)).one()
    return case, request, steps, run.step_index


@pytest.mark.parametrize("reason", ["unconfirmed", "repair_exists"])
def test_restart_does_not_start_twice(db, action_seed, reason):  # noqa: F811
    from aegisflow.manager.carry_out import restart

    item = action_seed()
    if reason == "unconfirmed":
        _add_unconfirmed(db, item)
    else:
        db.execute(update(t.manager_case).values(repair_run_id=item.case.run))
    case, request, steps, target = _restart_inputs(db, item)
    before = _all_rows(db)
    restart(db, case, request, item.case.at, REGISTRY, steps, target, case.task_id)
    assert _all_rows(db) == before


def test_restart_asks_if_plan_newer_than_failed_run(db, action_seed, monkeypatch):  # noqa: F811
    from aegisflow.manager import carry_out as actions

    item = action_seed()
    plan = dict(db.execute(select(t.plan)).one()._mapping)
    plan["version"] += 1
    db.execute(t.plan.insert().values(**plan))
    case, request, steps, target = _restart_inputs(db, item)
    monkeypatch.setattr(actions, "approved_plan", lambda *args, **kwargs: object())
    before = db.execute(select(t.stage_run)).all()
    actions.restart(db, case, request, item.case.at, REGISTRY, steps, target, case.task_id)
    assert db.scalar(select(t.manager_question.c.id)) is not None
    assert db.execute(select(t.stage_run)).all() == before
    assert db.execute(select(t.retry_grant)).all() == []


def test_back_to_task_rechecks_completed_target(db, action_seed, monkeypatch):  # noqa: F811
    from types import SimpleNamespace

    from aegisflow.manager import carry_out as actions

    item = action_seed()
    case, request, _, _ = _restart_inputs(db, item)
    task = db.execute(select(t.task).where(t.task.c.id == case.task_id)).one()
    db.execute(update(t.manager_case).values(ticket={"target_task": task.key}))
    monkeypatch.setattr(
        actions,
        "request_steps",
        lambda *args: (SimpleNamespace(task_key=task.key, skipped=False, stage_id=case.stage_id),),
    )
    monkeypatch.setattr(actions, "adapter_outputs", lambda *args: frozenset({"diff", "handoff"}))
    restarted = []
    monkeypatch.setattr(actions, "restart", lambda *args: restarted.append(True))
    actions._back_to_task(db, case, request, item.case.at, REGISTRY)
    assert not restarted
    assert db.scalar(select(t.manager_question.c.id)) is not None


def test_task_limit_counts_only_cases_after_answer(db, action_seed):  # noqa: F811
    from datetime import timedelta
    from uuid import uuid4

    item = action_seed()
    case = db.execute(select(t.manager_case)).one()
    request = db.execute(select(t.request)).one()
    old = _prior_case(db, case, item.case.at - timedelta(seconds=2))
    _prior_case(db, case, item.case.at + timedelta(seconds=3))
    db.execute(
        t.manager_question.insert().values(
            project_id=case.project_id,
            request_id=case.request_id,
            id=uuid4().hex,
            case_id=old,
            task_id=case.task_id,
            request_revision=1,
            payload={},
            created_at=item.case.at - timedelta(seconds=3),
            closed_at=item.case.at,
            closed_reason="answered",
            answered_at=item.case.at,
            option_id="retry",
            feedback="retry",
        )
    )
    facts = collect(db, case, request, REGISTRY, item.case.at, exclude_current=True)
    assert facts.request_used == 2
    assert facts.task_used == 1
    assert len(facts.earlier) == 1


@pytest.mark.parametrize("reason", ["unconfirmed", "writer", "refinement"])
def test_split_guards_ask_without_partial_changes(db, split_case, monkeypatch, reason):  # noqa: F811
    from datetime import timedelta

    from aegisflow.manager import split
    from aegisflow.manager.refine import Proposal
    from aegisflow.manager.refine import Refused as SplitRefused

    item = split_case
    if reason == "unconfirmed":
        _add_unconfirmed(db, item)
    elif reason == "writer":
        db.execute(
            update(t.attempt)
            .where(t.attempt.c.id == item.case.lease.attempt_id)
            .values(
                holds_write=True,
                ended_at=None,
                outcome=None,
                lease_expires_at=item.case.at + timedelta(minutes=1),
            )
        )
    else:
        monkeypatch.setattr(split, "persist_refinement", lambda *args: SplitRefused(code="criteria"))
    case, request, _, _ = _restart_inputs(db, item)
    before = tuple(db.execute(select(table)).all() for table in (t.plan, t.task, t.stage_run, t.retry_grant))
    split.apply(db, case, request, item.case.at, REGISTRY, Proposal(pieces=item.proposed))
    assert (
        db.scalar(select(t.manager_question.c.id).where(t.manager_question.c.closed_at.is_(None))) is not None
    )
    assert (
        tuple(db.execute(select(table)).all() for table in (t.plan, t.task, t.stage_run, t.retry_grant))
        == before
    )


def test_split_cancels_queued_old_plan_and_claim_refuses(db, split_case):  # noqa: F811
    from uuid import uuid4

    from aegisflow.manager import split
    from aegisflow.manager.refine import Proposal
    from aegisflow.orchestration.claim import NotClaimed, claim
    from aegisflow.orchestration.policy import EnginePolicy

    item = split_case
    run = dict(db.execute(select(t.stage_run).where(t.stage_run.c.id == item.case.run)).one()._mapping)
    run.pop("seq")
    run.update(id=uuid4().hex, status="queued", reason=None, run_no=100)
    db.execute(t.stage_run.insert().values(**run))
    case, request, _, _ = _restart_inputs(db, item)
    split.apply(db, case, request, item.case.at, REGISTRY, Proposal(pieces=item.proposed))
    row = db.execute(select(t.stage_run).where(t.stage_run.c.id == run["id"])).one()
    assert (row.status, row.reason) == ("cancelled", "split")
    result = claim(
        db,
        case.project_id,
        row.id,
        "guard-worker",
        policy=EnginePolicy(),
        registry=REGISTRY,
        now=item.case.at,
    )
    assert isinstance(result, NotClaimed)
    assert db.scalar(select(t.attempt.c.id).where(t.attempt.c.stage_run_id == row.id)) is None
