"""Mở hồ sơ sau luật cố định; không gọi model ở đường chốt lỗi."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import func, insert, select, update

from aegisflow.contracts.entities import ErrorKind
from aegisflow.db import tables as t
from aegisflow.orchestration import commit as c
from aegisflow.orchestration.policy import EnginePolicy
from tests.orchestration.conftest import REGISTRY


def fail(conn, case, kind, **kwargs):
    return c.fail_attempt(
        conn, case.lease, kind, registry=REGISTRY, policy=EnginePolicy(), now=case.at, **kwargs
    )


@pytest.mark.parametrize(
    "stage,kind",
    [
        ("verify", ErrorKind.TEST_FAIL),
        ("review", ErrorKind.REVIEW_CHANGES),
        ("implement", ErrorKind.NO_CHANGE),
        ("intake", ErrorKind.ARTIFACT_INVALID),
    ],
)
def test_exhausted_failure_opens_one_case(db, commit_case, stage, kind):
    case = commit_case(stage)
    db.execute(update(t.request).values(extra_attempts=4))
    result = fail(db, case, kind)
    assert (result.action, result.reason) == ("blocked", "manager_fixing")
    row = db.execute(select(t.manager_case)).one()
    assert (row.attempt_id, row.state, row.blocked_reason, row.original_status) == (
        case.lease.attempt_id,
        "queued",
        "retry_limit",
        "failed",
    )
    assert row.action is None and row.ticket is None and row.ended_at is None
    assert row.signature and row.revision == 1
    assert db.scalar(select(t.request.c.blocked_reason)) == "manager_fixing"
    assert db.scalar(select(t.attempt.c.ended_at).where(t.attempt.c.id == row.attempt_id)) == case.at
    assert not db.execute(select(t.outbox)).all()


@pytest.mark.parametrize(
    "kind",
    [
        ErrorKind.QUOTA,
        ErrorKind.AUTH,
        ErrorKind.BUDGET,
        ErrorKind.RECONCILIATION_REQUIRED,
    ],
)
def test_protected_failure_never_opens_case(db, commit_case, kind):
    case = commit_case("implement")
    result = fail(db, case, kind)
    assert result.reason == kind.value
    assert db.scalar(select(func.count()).select_from(t.manager_case)) == 0


@pytest.mark.parametrize(
    ("kind", "code"),
    [(ErrorKind.SANDBOX_VIOLATION, "sandbox_violation"), (ErrorKind.SECURITY_BLOCKED, "security_high")],
)
def test_security_and_isolation_stops_ask_without_a_model(db, commit_case, kind, code):
    case = commit_case(REGISTRY.workflows["feature"].per_task[0])
    result = fail(db, case, kind)
    assert (result.action, result.reason) == ("blocked", "manager_question")
    stopped = db.execute(select(t.manager_case)).one()
    assert stopped.state == "stopped" and stopped.stop_reason == code
    question = db.execute(select(t.manager_question).where(t.manager_question.c.closed_at.is_(None))).one()
    assert question.code == code and 2 <= len(question.payload["options"]) <= 3
    assert db.scalar(select(func.count()).select_from(t.manager_call)) == 0
    decision = db.execute(
        select(t.manager_decision).where(t.manager_decision.c.code == "manager_case_stopped")
    ).one()
    assert decision.before["signature"] and decision.after == {"reason": code, "allowed": False}


def test_fixed_rule_precedes_case(db, commit_case):
    case = commit_case("verify")
    assert fail(db, case, ErrorKind.TEST_FAIL).action == "route"
    assert db.scalar(select(func.count()).select_from(t.manager_case)) == 0


def test_switch_off_preserves_failure_rows(db, commit_case):
    case = commit_case("verify")
    db.execute(
        insert(t.safe_setting).values(
            key="manager_fix",
            value={"enabled": False, "perTask": 3, "perRequest": 10},
            revision=1,
            changed_by="test",
        )
    )
    db.execute(update(t.request).values(extra_attempts=4))
    assert fail(db, case, ErrorKind.TEST_FAIL).action == "failed"
    assert db.scalar(select(t.request.c.blocked_reason)) == "retry_limit"
    assert db.scalar(select(func.count()).select_from(t.manager_case)) == 0
    assert db.scalars(select(t.event.c.type)).all() == ["stage.failed"]


def test_two_workers_and_replay_create_one_case(engine, db, commit_case):
    case = commit_case("implement")
    with engine.begin() as conn:
        conn.execute(update(t.request).values(extra_attempts=4))
    barrier = Barrier(2)

    def finish():
        barrier.wait(timeout=10)
        with engine.begin() as conn:
            try:
                return fail(conn, case, ErrorKind.NO_CHANGE).reason
            except c.LeaseLost:
                return "lease_lost"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = tuple(pool.map(lambda _: finish(), range(2)))
    assert sorted(outcomes, key=str) == ["lease_lost", "manager_fixing"]
    assert db.scalar(select(func.count()).select_from(t.manager_case)) == 1
    with pytest.raises(c.LeaseLost):
        fail(db, case, ErrorKind.NO_CHANGE)
    assert db.scalar(select(func.count()).select_from(t.manager_case)) == 1


@pytest.mark.parametrize("status", ["cancelled", "waiting_approval", "merged"])
def test_protected_request_state_never_opens_case(db, commit_case, status):
    case = commit_case("implement")
    db.execute(update(t.request).values(status=status, extra_attempts=4))
    with pytest.raises(c.LeaseLost):
        fail(db, case, ErrorKind.NO_CHANGE)
    assert db.scalar(select(func.count()).select_from(t.manager_case)) == 0


@pytest.mark.parametrize("reason", ["approval_missing", "approval_refused", "budget_time", "auth"])
def test_protected_block_reason_never_opens_case(db, commit_case, reason):
    case = commit_case("implement")
    fail(db, case, ErrorKind.ENVIRONMENT_MISSING, block_reason=reason)
    assert db.scalar(select(func.count()).select_from(t.manager_case)) == 0


def test_open_high_security_finding_stops_and_asks(db, commit_case):
    case = commit_case("implement")
    from tests.api.conftest import artifact_row

    db.execute(
        insert(t.artifact).values(
            **artifact_row(
                case.p,
                case.r,
                case.run,
                case.lease.attempt_id,
                "security",
                content={"findings": [{"status": "open", "severity": "high"}], "passed": False},
            )
        )
    )
    db.execute(update(t.request).values(extra_attempts=4))
    result = fail(db, case, ErrorKind.NO_CHANGE)
    assert (result.action, result.reason) == ("blocked", "manager_question")
    stopped = db.execute(select(t.manager_case)).one()
    assert stopped.state == "stopped" and stopped.stop_reason == "security_high"
    question = db.execute(select(t.manager_question).where(t.manager_question.c.closed_at.is_(None))).one()
    assert question.code == "security_high" and 2 <= len(question.payload["options"]) <= 3
    assert db.scalar(select(func.count()).select_from(t.manager_call)) == 0
    decision = db.execute(
        select(t.manager_decision).where(t.manager_decision.c.code == "manager_case_stopped")
    ).one()
    assert decision.before["signature"] and decision.after == {"reason": "security_high", "allowed": False}


def test_failed_transaction_leaves_no_case(engine, db, commit_case):
    case = commit_case("implement")
    with pytest.raises(RuntimeError), engine.begin() as conn:
        conn.execute(update(t.request).values(extra_attempts=4))
        assert fail(conn, case, ErrorKind.NO_CHANGE).reason == "manager_fixing"
        raise RuntimeError("rollback")
    assert db.scalar(select(func.count()).select_from(t.manager_case)) == 0
    assert db.scalar(select(t.request.c.status)) == "running"
    assert db.scalar(select(t.attempt.c.ended_at).where(t.attempt.c.id == case.lease.attempt_id)) is None


def test_signature_normalises_noise_and_keeps_real_error():
    from aegisflow.manager.cases import signature

    first = signature(
        "verify",
        "task",
        "test_fail",
        "pytest",
        "2026-12-29T10:23:45Z /tmp/aegis-one/a.py:12:3 TypeError: broken",
    )
    second = signature(
        "verify",
        "task",
        "test_fail",
        "pytest",
        "2026-12-30T11:24:46Z /tmp/aegis-two/a.py:55:8 TypeError: broken",
    )
    assert first == second
    assert first != signature("verify", "task", "test_fail", "pytest", "TypeError: different")
    assert first != signature("verify", "task", "test_fail", "npm test", "TypeError: broken")


@pytest.mark.parametrize(
    "values",
    [
        {"perTask": 0},
        {"perTask": 6},
        {"perRequest": 0},
        {"perRequest": 31},
        {"enabled": "true"},
        {"perTask": True},
        {"unknown": True},
    ],
)
def test_safe_settings_reject_values_outside_contract(values):
    from pydantic import ValidationError

    from aegisflow.manager.settings import ManagerFix

    with pytest.raises(ValidationError):
        ManagerFix.model_validate(values)


@pytest.mark.parametrize("limit", ["perTask", "perRequest"])
def test_opening_limits_count_accepted_actions_only(engine, db, commit_case, limit):
    from uuid import uuid4

    case = commit_case("implement")
    db.execute(
        insert(t.safe_setting).values(key="manager_fix", value={limit: 1}, revision=1, changed_by="test")
    )
    db.execute(update(t.request).values(extra_attempts=4))
    # Lượt trước của cùng task đã có hành động được nhận.
    previous = uuid4().hex
    db.execute(
        insert(t.attempt).values(
            project_id=case.p,
            request_id=case.r,
            stage_run_id=case.run,
            id=previous,
            generation=0,
            policy_epoch=0,
            ended_at=case.at,
        )
    )
    db.execute(
        insert(t.manager_case).values(
            project_id=case.p,
            request_id=case.r,
            id=uuid4().hex,
            stage_run_id=case.run,
            attempt_id=previous,
            task_id=case.task,
            stage_id=db.scalar(select(t.stage_run.c.stage_id).where(t.stage_run.c.id == case.run)),
            error_kind="no_change",
            blocked_reason="retry_limit",
            original_status="failed",
            signature="a" * 64,
            state="decided",
            action="retry_with_guidance",
            ticket={},
            ended_at=case.at,
        )
    )
    result = fail(db, case, ErrorKind.NO_CHANGE)
    assert (result.action, result.reason) == ("blocked", "manager_question")
    assert db.scalar(select(func.count()).select_from(t.manager_case)) == 2
    assert db.scalar(select(t.manager_question.c.id)) is not None
    stop = db.execute(
        select(t.manager_decision).where(t.manager_decision.c.code == "manager_case_stopped")
    ).one()
    assert stop.action == "stopped" and stop.cause == ("per_task" if limit == "perTask" else "per_request")


@pytest.mark.parametrize("action", ["cancel", "retry", "retry_request"])
def test_owner_command_closes_open_case(engine, db, commit_case, owner, action):
    from aegisflow.api.commands import CommandContext, Recorded
    from aegisflow.api.controls import VersionBody, _control, _retry, _retry_request
    from aegisflow.api.sessions import Actor, SessionStore
    from aegisflow.db.engine import etag_of

    case = commit_case("intake" if action == "retry_request" else "implement")
    db.execute(update(t.request).values(extra_attempts=4))
    fail(db, case, ErrorKind.NO_CHANGE)
    row = db.execute(select(t.request)).one()
    target = db.execute(select(t.task)).one() if action == "retry" else row
    sessions = SessionStore(engine)
    sessions.clock = lambda: case.at
    ctx = CommandContext(
        engine=engine,
        sessions=sessions,
        token="unused",
        actor=Actor(id=owner, kind="owner"),
        project_id=case.p,
        idempotency_key="owner",
        if_match=etag_of(target.id, target.revision),
        trace_id="test",
    )
    if action == "cancel":
        result = _control(ctx, REGISTRY, "cancel", case.r, VersionBody(revision=target.revision), db)
    elif action == "retry":
        result = _retry(ctx, REGISTRY, target.id, VersionBody(revision=target.revision), db)
    else:
        result = _retry_request(ctx, REGISTRY, case.r, VersionBody(revision=target.revision), db)
    assert isinstance(result, Recorded)
    closed = db.execute(select(t.manager_case)).one()
    assert (closed.state, closed.stop_reason, closed.ended_at) == (
        "stopped",
        "owner_cancel" if action == "cancel" else "owner_retry",
        case.at,
    )
    assert closed.claim_owner is None and closed.claim_expires_at is None
    assert db.scalar(select(t.request.c.blocked_reason)) != "manager_fixing"


def test_ask_manager_does_not_tell_owner_to_act_on_open_case(db, commit_case):
    from aegisflow.ask_manager.access import Scope
    from aegisflow.ask_manager.request_tools import ListRequestsArgs, list_requests

    case = commit_case("implement")
    db.execute(update(t.request).values(extra_attempts=4))
    fail(db, case, ErrorKind.NO_CHANGE)
    scope = Scope(actor_id="owner", is_owner=True, project_id=case.p, project_ids=(case.p,))
    assert list_requests(db, scope, ListRequestsArgs(waiting_for_owner=True)).rows == ()
    result = list_requests(db, scope, ListRequestsArgs())
    assert len(result.rows) == 1 and "manager" in result.rows[0]


def test_manager_retry_of_system_design_keeps_failed_pre_plan_step():
    from types import SimpleNamespace

    from aegisflow.manager.answer import _failed_before_plan
    from aegisflow.orchestration.registry import RequestFlags

    steps = REGISTRY.expand(
        "feature",
        RequestFlags(
            touches_ui=False,
            touches_backend=True,
            has_approved_baseline=False,
            design_choice="always",
            design="full",
        ),
        {},
    )
    design_index = next(i for i, step in enumerate(steps) if step.stage_id == "system_design")
    assert _failed_before_plan(SimpleNamespace(step_index=design_index), steps, REGISTRY)
    plan_index = next(i for i, step in enumerate(steps) if step.stage_id == "plan")
    assert not _failed_before_plan(SimpleNamespace(step_index=plan_index), steps, REGISTRY)


def test_overview_keeps_manager_case_out_of_owner_queue(db, commit_case):
    from aegisflow.api.portfolio import _owner_queue

    case = commit_case("implement")
    db.execute(update(t.request).values(extra_attempts=4))
    fail(db, case, ErrorKind.NO_CHANGE)
    queue = _owner_queue(db, (case.p,), {case.p: {"id": case.p, "name": "Project"}})
    assert queue.total == 0 and queue.items == ()


def test_migration_upgrade_downgrade_preserves_request(scratch):
    from alembic import command
    from sqlalchemy import text

    from aegisflow.db.migrate import alembic_config, migrate, schema_report

    other = scratch()
    with other.begin() as conn:
        migrate(conn, "0033_no_change")
        conn.execute(insert(t.project).values(id="p", name="Project"))
        conn.execute(
            insert(t.request).values(
                project_id="p",
                id="r",
                key="REQ-001",
                title="Request",
                workflow="feature",
                status="blocked",
                blocked_reason="test_fail",
            )
        )
    with other.begin() as conn:
        migrate(conn)
        first = schema_report(conn)
        conn.execute(
            insert(t.safe_setting).values(
                key="manager_fix", value={"enabled": False}, revision=1, changed_by="test"
            )
        )
        command.downgrade(alembic_config(conn), "0033_no_change")
        assert "manager_case" not in schema_report(conn).tables
        assert conn.scalar(select(t.request.c.blocked_reason)) == "test_fail"
        assert conn.scalar(text("SELECT count(*) FROM safe_setting WHERE key = 'manager_fix'")) == 0
        assert migrate(conn) == first


def test_exhausted_fix_does_not_override_approval_failure(db, commit_case):
    case = commit_case("implement")
    db.execute(update(t.request).values(extra_attempts=4))
    fail(db, case, ErrorKind.NO_CHANGE, block_reason="approval_missing")
    assert db.scalar(select(func.count()).select_from(t.manager_case)) == 0


def test_security_in_another_task_stops_and_asks(db, commit_case):
    from tests.api.conftest import artifact_row

    case = commit_case("implement")
    for task_id, severity in ((case.task, "critical"), (None, None)):
        db.execute(
            insert(t.artifact).values(
                **artifact_row(
                    case.p,
                    case.r,
                    case.run,
                    case.lease.attempt_id,
                    "security",
                    task_id=task_id,
                    scope="task" if task_id else "request",
                    content={
                        "findings": [{"status": "open", "severity": severity}] if severity else [],
                        "passed": severity is None,
                    },
                )
            )
        )
    db.execute(update(t.request).values(extra_attempts=4))
    result = fail(db, case, ErrorKind.NO_CHANGE)
    assert (result.action, result.reason) == ("blocked", "manager_question")
    assert db.scalar(select(t.manager_case.c.stop_reason)) == "security_high"
    assert (
        db.scalar(select(t.manager_question.c.code).where(t.manager_question.c.closed_at.is_(None)))
        == "security_high"
    )


def test_signature_and_code_digest_are_independent(db, commit_case, monkeypatch):
    from aegisflow.ask_manager import provider
    from aegisflow.execution.adapter import LastError
    from tests.api.conftest import artifact_row

    def forbidden(*args, **kwargs):
        raise AssertionError("model_called_during_finish")

    monkeypatch.setattr(provider, "call", forbidden)
    case = commit_case("implement")
    db.execute(
        insert(t.artifact).values(
            **artifact_row(
                case.p,
                case.r,
                case.run,
                case.lease.attempt_id,
                "diff",
                scope="task",
                task_id=case.task,
                sha256="b" * 64,
                created_at=case.at,
            )
        )
    )
    db.execute(update(t.request).values(extra_attempts=4))
    fail(db, case, ErrorKind.NO_CHANGE, cause=LastError(code="no_change", items=("TypeError: broken",)))
    row = db.execute(select(t.manager_case)).one()
    from aegisflow.manager.cases import signature

    assert row.code_digest == "b" * 64
    assert row.signature == signature(
        row.stage_id, case.task, "no_change", None, "no_change\nTypeError: broken"
    )


@pytest.mark.parametrize("original_status", ["blocked", "failed"])
def test_downgrade_restores_open_case_stop_point(engine, db, commit_case, original_status):
    from alembic import command

    from aegisflow.db.migrate import alembic_config, migrate

    case = commit_case("implement")
    with engine.begin() as conn:
        conn.execute(update(t.request).values(extra_attempts=4))
        fail(conn, case, ErrorKind.NO_CHANGE)
        conn.execute(update(t.manager_case).values(original_status=original_status))
    try:
        with engine.begin() as conn:
            command.downgrade(alembic_config(conn), "0033_no_change")
            row = conn.execute(select(t.request.c.status, t.request.c.blocked_reason)).one()
            assert (row.status, row.blocked_reason) == (original_status, "retry_limit")
    finally:
        with engine.begin() as conn:
            migrate(conn)
