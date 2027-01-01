"""Quyết định và lượt sửa cùng một giao dịch PostgreSQL."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import func, insert, select, update

from aegisflow.contracts.base import canonical_json
from aegisflow.contracts.entities import ErrorKind
from aegisflow.db import tables as t
from aegisflow.manager.cycle import CaseCycle
from aegisflow.manager.ticket import Ticket
from aegisflow.orchestration.commit import fail_attempt
from aegisflow.orchestration.policy import EnginePolicy
from tests.manager.test_ticket import payload
from tests.orchestration.conftest import REGISTRY, plan_design_bundle, run_jobs


@pytest.fixture
def action_seed(engine, db, commit_case, owner):
    def seed(stage_id="implement", *, exhausted=True):
        case = commit_case(stage_id, touches_ui=stage_id == "browser_qa")
        with engine.begin() as conn:
            conn.execute(update(t.request).values(extra_attempts=4 if exhausted else 0))
            for artifact in conn.execute(select(t.artifact)).all():
                value = (
                    artifact.content if artifact.content is not None else case.values.get(artifact.kind, {})
                )
                data = canonical_json(value) if isinstance(value, dict) else value.encode()
                digest = case.store.write(data)
                conn.execute(
                    update(t.artifact)
                    .where(t.artifact.c.id == artifact.id)
                    .values(
                        sha256=digest,
                        blob_sha256=digest,
                        size_bytes=len(data),
                    )
                )
            plan = conn.execute(select(t.plan)).one()
            conn.execute(
                insert(t.gate).values(
                    project_id=case.p,
                    request_id=case.r,
                    gate_run_id=case.run,
                    kind="plan",
                    target_revision=1,
                    revision=1,
                    digest=plan.digest,
                    design_bundle=plan_design_bundle(conn, case.p, case.r),
                    blockers=[],
                )
            )
            conn.execute(
                insert(t.approval).values(
                    project_id=case.p,
                    request_id=case.r,
                    id=uuid4().hex,
                    gate_run_id=case.run,
                    gate="plan",
                    target_id=case.r,
                    revision=1,
                    digest=plan.digest,
                    design_bundle=plan_design_bundle(conn, case.p, case.r),
                    decision="approved",
                    actor_id=owner,
                    active=True,
                )
            )
            reports = ()
            error: ErrorKind | None = ErrorKind.NO_CHANGE
            if stage_id == "verify":
                from aegisflow.orchestration.commit import prepare_outputs

                content = case.values["verify"] | {"passed": False}
                (case.output / "verify.json").write_bytes(canonical_json(content))
                reports = prepare_outputs(case.store, case.scope, case.stage, "feature", case.output)
                error = ErrorKind.TEST_FAIL
            if stage_id == "browser_qa":
                from aegisflow.execution.fake_delivery_content import BUILDERS
                from aegisflow.execution.fake_plan_content import _acceptance
                from aegisflow.orchestration.commit import prepare_outputs

                content = BUILDERS["browser_qa"](
                    SimpleNamespace(), 1, "a" * 40, _acceptance(), REGISTRY, "TASK-001"
                )
                content.update(passed=False, criteria=[dict(id="app", result="fail", note="app")])
                (case.output / "browser_qa.json").write_bytes(canonical_json(content))
                (case.output / "screenshots").write_bytes(b"simulated")
                reports = prepare_outputs(case.store, case.scope, case.stage, "feature", case.output)
                error = ErrorKind.QA_FAIL
                design_gate = uuid4().hex
                gate_stage = next(
                    key
                    for key in REGISTRY.workflows["feature"].design.stages
                    if REGISTRY.stages[key].kind == "gate"
                )
                conn.execute(
                    insert(t.stage_run).values(
                        project_id=case.p,
                        request_id=case.r,
                        id=design_gate,
                        stage_id=gate_stage,
                        scope="request",
                        status="succeeded",
                        revision=1,
                    )
                )
                conn.execute(
                    insert(t.gate).values(
                        project_id=case.p,
                        request_id=case.r,
                        gate_run_id=design_gate,
                        kind="design",
                        target_revision=1,
                        revision=1,
                        digest=plan.digest,
                        blockers=[],
                    )
                )
                conn.execute(
                    insert(t.approval).values(
                        project_id=case.p,
                        request_id=case.r,
                        id=uuid4().hex,
                        gate_run_id=design_gate,
                        gate="design",
                        target_id=case.r,
                        revision=1,
                        digest=plan.digest,
                        decision="approved",
                        actor_id=owner,
                        active=True,
                    )
                )
            fail_attempt(
                conn,
                case.lease,
                error,
                reports=reports,
                registry=REGISTRY,
                policy=EnginePolicy(),
                now=case.at,
            )
        cycle = CaseCycle(engine, "worker-one", REGISTRY, case.store, clock=lambda: case.at)
        value = payload("retry_with_guidance")
        value["evidence"][0]["source"] = "history"
        value["guidance"] = "Read src/app.py and implement the accepted task."
        return SimpleNamespace(case=case, cycle=cycle, ticket=Ticket.model_validate(value))

    return seed


@pytest.fixture
def action_case(action_seed, request):
    return action_seed(getattr(request, "param", "implement"))


def test_no_change_exhausted_retry_runs_with_note_and_resolves(engine, db, action_case):
    from aegisflow.execution.fake_adapter import FakeAdapter

    item = action_case
    claimed = item.cycle._claim()
    item.cycle._finish(claimed, ticket=item.ticket)
    item.cycle._finish(claimed, ticket=item.ticket)
    assert db.scalar(select(t.request.c.status)) == "running"
    row = db.execute(select(t.manager_case)).one()
    assert row.repair_run_id != item.case.run and row.outcome == "pending"
    assert db.scalar(select(t.request.c.extra_attempts)) == 4
    grants = db.execute(select(t.retry_grant)).all()
    assert len(grants) == 1 and grants[0].cause == "manager"
    assert grants[0].stage_run_id == row.repair_run_id
    db.rollback()
    inputs = []
    fake = FakeAdapter(REGISTRY)

    class Capture:
        def run(self, data, output, stop):
            inputs.append(data)
            return fake.run(data, output, stop)

    outcomes = run_jobs(engine, item.case.store, Capture())
    assert inputs, outcomes
    assert inputs and inputs[0].manager_note == item.ticket.guidance
    assert all(data.manager_note is None for data in inputs[1:])
    assert db.scalar(select(t.manager_case.c.outcome)) == "resolved"
    assert all(item.ticket.guidance not in str(v) for v in db.scalars(select(t.event.c.payload)))


@pytest.mark.parametrize("change", ["cancelled", "approval"])
def test_finish_checks_request_and_plan_again(engine, db, action_case, change):
    item = action_case
    claimed = item.cycle._claim()
    with engine.begin() as conn:
        if change == "cancelled":
            conn.execute(update(t.request).values(status="cancelled"))
        else:
            conn.execute(update(t.approval).values(active=False))
    item.cycle._finish(claimed, ticket=item.ticket)
    assert db.scalar(select(func.count()).select_from(t.retry_grant)) == 0
    assert db.scalar(select(t.request.c.status)) == ("cancelled" if change == "cancelled" else "blocked")
    if change == "approval":
        assert db.scalar(select(t.request.c.blocked_reason)) == "manager_question"


def test_second_failure_marks_prior_try(engine, db, action_case):
    from aegisflow.execution.adapter import StageResult
    from aegisflow.manager.decide import collect

    item = action_case
    item.cycle._finish(item.cycle._claim(), ticket=item.ticket)

    class Fails:
        def run(self, data, output, stop):
            return StageResult(error_kind=ErrorKind.NO_CHANGE)

    run_jobs(engine, item.case.store, Fails())
    rows = db.execute(select(t.manager_case).order_by(t.manager_case.c.created_at, t.manager_case.c.id)).all()
    assert len(rows) == 2
    prior = next(row for row in rows if row.action is not None)
    current = next(row for row in rows if row.state == "queued")
    assert prior.outcome == "failed_again"
    request = db.execute(select(t.request)).one()
    assert len(collect(db, current, request, REGISTRY, item.case.at).earlier) == 1


def test_finish_rejects_changed_plan_version(engine, db, action_case):
    item = action_case
    claimed = item.cycle._claim()
    with engine.begin() as conn:
        conn.execute(update(t.plan).values(version=2))
    item.cycle._finish(claimed, ticket=item.ticket)
    assert db.scalar(select(func.count()).select_from(t.retry_grant)) == 0
    assert db.scalar(select(t.request.c.blocked_reason)) == "manager_question"


@pytest.mark.parametrize("when", ["claim", "finish"])
def test_unconfirmed_runtime_waits_without_starting(engine, db, action_case, when):
    item = action_case
    claimed = item.cycle._claim() if when == "finish" else None
    with engine.begin() as conn:
        conn.execute(
            insert(t.runtime_profile).values(
                id="profile",
                cli="claude",
                cli_version="test",
                os="linux",
                backend="test",
                binary_sha256="a" * 64,
            )
        )
        conn.execute(
            insert(t.runtime_attempt).values(
                project_id=item.case.p,
                attempt_id=item.case.lease.attempt_id,
                profile_id="profile",
                container_name="manager-test",
            )
        )
    if when == "claim":
        assert item.cycle._claim() is None
        assert db.scalar(select(t.manager_case.c.state)) == "queued"
    else:
        item.cycle._finish(claimed, ticket=item.ticket)
        row = db.execute(select(t.manager_case)).one()
        assert (row.state, row.stop_reason) == ("queued", None)
        assert db.scalar(select(t.manager_question.c.id)) is None
    assert db.scalar(select(func.count()).select_from(t.retry_grant)) == 0


@pytest.mark.parametrize("point", ["grant", "run", "outcome"])
def test_crash_rolls_back_whole_restart(engine, db, action_case, point):
    from sqlalchemy import event

    item = action_case
    claimed = item.cycle._claim()
    before = db.scalar(select(func.count()).select_from(t.stage_run))
    db.rollback()

    class Killed(BaseException):
        pass

    def crash(conn, cursor, statement, parameters, context, many):
        if (
            (point == "grant" and statement.startswith("INSERT INTO retry_grant"))
            or (point == "run" and statement.startswith("INSERT INTO stage_run"))
            or (
                point == "outcome"
                and statement.startswith("UPDATE manager_case")
                and "repair_run_id=" in statement
            )
        ):
            raise Killed()

    event.listen(engine, "after_cursor_execute", crash)
    try:
        with pytest.raises(Killed):
            item.cycle._finish(claimed, ticket=item.ticket)
    finally:
        event.remove(engine, "after_cursor_execute", crash)
    assert db.scalar(select(func.count()).select_from(t.stage_run)) == before
    assert db.scalar(select(func.count()).select_from(t.retry_grant)) == 0
    assert db.scalar(select(t.manager_case.c.state)) == "asking"
    db.rollback()
    item.cycle._finish(claimed, ticket=item.ticket)
    item.cycle._finish(claimed, ticket=item.ticket)
    assert db.scalar(select(func.count()).select_from(t.stage_run)) == before + 1
    assert db.scalar(select(func.count()).select_from(t.retry_grant)) == 1


def test_two_workers_finish_one_run_and_grant(engine, db, action_case):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    item = action_case
    claimed = item.cycle._claim()
    other = CaseCycle(engine, "worker-two", REGISTRY, item.case.store, clock=lambda: item.case.at)
    assert other._claim() is None
    barrier = Barrier(2)

    def finish():
        barrier.wait(timeout=5)
        item.cycle._finish(claimed, ticket=item.ticket)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.submit(finish), pool.submit(finish)
        first.result(timeout=10)
        second.result(timeout=10)
    assert db.scalar(select(func.count()).select_from(t.retry_grant)) == 1
    assert (
        db.scalar(select(func.count()).select_from(t.stage_run).where(t.stage_run.c.status == "queued")) == 1
    )


def test_unfinished_diff_survives_supersede(engine, db, action_case):
    from aegisflow.api.artifacts import insert_prepared
    from aegisflow.contracts.artifacts import UNFINISHED_DIFF
    from aegisflow.execution.adapter import StageResult
    from aegisflow.orchestration.commit import prepare_unfinished

    item = action_case
    patch = (
        b"diff --git a/src/app.py b/src/app.py\n--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1 @@\n-old\n+new\n"
    )
    prepared = prepare_unfinished(
        item.case.store, item.case.scope.model_copy(update={"kind": UNFINISHED_DIFF}), patch
    )
    assert prepared is not None
    with engine.begin() as conn:
        insert_prepared(conn, prepared)
    item.cycle._finish(item.cycle._claim(), ticket=item.ticket)
    inputs = []

    class Capture:
        def run(self, data, output, stop):
            inputs.append(data)
            return StageResult(error_kind=ErrorKind.NO_CHANGE)

    run_jobs(engine, item.case.store, Capture())
    assert len(inputs) == 1
    assert inputs[0].feedback[UNFINISHED_DIFF].content == patch
    assert prepared.ref.id in db.scalar(
        select(t.attempt.c.input_artifact_ids).where(
            t.attempt.c.id == inputs[0].attempt_id,
        )
    )
    assert db.scalar(select(t.stage_run.c.reason).where(t.stage_run.c.id == item.case.run)) == "superseded"


def test_browser_qa_repairs_owner_then_runs_checks_again(engine, db, action_seed):
    from aegisflow.execution.fake_adapter import FakeAdapter
    from aegisflow.orchestration.outputs import adapter_outputs

    item = action_seed("browser_qa")
    item.cycle._finish(item.cycle._claim(), ticket=item.ticket)
    row = db.execute(select(t.manager_case)).one()
    repair = db.execute(select(t.stage_run).where(t.stage_run.c.id == row.repair_run_id)).one()
    assert repair.task_id == item.case.task
    assert adapter_outputs(REGISTRY.stages[repair.stage_id], "feature") == frozenset({"diff", "handoff"})
    assert row.outcome == "pending"
    db.rollback()
    inputs = []
    fake = FakeAdapter(REGISTRY)

    class Capture:
        def run(self, data, output, stop):
            inputs.append(data)
            return fake.run(data, output, stop)

    outcomes = run_jobs(engine, item.case.store, Capture())
    kinds = {kind for data in inputs for kind in adapter_outputs(REGISTRY.stages[data.stage_id], "feature")}
    assert {"diff", "verify", "browser_qa", "security", "review"} <= kinds, outcomes
    assert "browser_qa" in inputs[0].feedback
    assert inputs[0].manager_note == item.ticket.guidance
    assert all(data.manager_note is None for data in inputs[1:])
    assert db.scalar(select(t.manager_case.c.outcome)) == "resolved"
    assert db.scalar(select(t.stage_run.c.reason).where(t.stage_run.c.id == item.case.run)) == "superseded"


def test_finish_masks_note_before_storing(engine, db, action_case):
    item = action_case
    private = "sk-" + "a1B2c3D4" * 6
    ticket = item.ticket.model_copy(update={"guidance": "Read src/app.py " + private})
    item.cycle._finish(item.cycle._claim(), ticket=ticket)
    stored = db.scalar(select(t.manager_case.c.ticket))
    leaked = private in stored["guidance"]
    assert not leaked
    assert len(stored["guidance"]) <= 1500


def test_changed_task_does_not_restart(engine, db, action_case):
    item = action_case
    claimed = item.cycle._claim()
    with engine.begin() as conn:
        conn.execute(update(t.task).values(status="completed"))
    item.cycle._finish(claimed, ticket=item.ticket)
    assert db.scalar(select(func.count()).select_from(t.retry_grant)) == 0
    assert db.scalar(select(t.request.c.blocked_reason)) == "manager_question"


def test_note_stays_with_requeued_run(engine, db, action_case):
    from aegisflow.execution.adapter import StageResult
    from aegisflow.execution.fake_adapter import FakeAdapter

    item = action_case
    with engine.begin() as conn:
        conn.execute(update(t.request).values(extra_attempts=3))
    item.cycle._finish(item.cycle._claim(), ticket=item.ticket)
    inputs = []
    fake = FakeAdapter(REGISTRY)

    class Capture:
        def run(self, data, output, stop):
            inputs.append(data)
            if len(inputs) == 1:
                return StageResult(error_kind=ErrorKind.TIMEOUT)
            return fake.run(data, output, stop)

    def no_wait():
        with engine.begin() as conn:
            conn.execute(update(t.stage_run).values(not_before=None))

    run_jobs(engine, item.case.store, Capture(), on_job_done=no_wait)
    assert len(inputs) >= 2
    first, second = inputs[:2]
    assert first.run_id == second.run_id and first.attempt_id != second.attempt_id
    assert first.manager_note == second.manager_note == item.ticket.guidance
    assert all(data.manager_note is None for data in inputs[2:])
    assert db.scalar(select(t.manager_case.c.outcome)) == "resolved"


def test_task_verify_three_failures_repairs_code_with_note(engine, db, action_seed):
    from aegisflow.execution.fake_adapter import FakeAdapter
    from aegisflow.orchestration.outputs import adapter_outputs
    from aegisflow.orchestration.repair import repair_target

    item = action_seed("verify", exhausted=False)
    fake = FakeAdapter(
        REGISTRY,
        script={
            ("verify", "TASK-001", 1): "report",
            ("verify", "TASK-001", 2): "report",
        },
    )
    run_jobs(engine, item.case.store, fake)
    failed = db.execute(
        select(t.stage_run).where(
            t.stage_run.c.stage_id == "verify",
            t.stage_run.c.status == "failed",
        )
    ).all()
    assert len(failed) == 3
    request = db.execute(select(t.request)).one()
    assert request.blocked_reason == "manager_fixing"
    assert repair_target(db, request, REGISTRY) is None
    db.rollback()
    item.cycle._finish(item.cycle._claim(), ticket=item.ticket)
    case = db.execute(select(t.manager_case)).one()
    run = db.execute(select(t.stage_run).where(t.stage_run.c.id == case.repair_run_id)).one()
    assert run.task_id == item.case.task
    assert adapter_outputs(REGISTRY.stages[run.stage_id], "feature") == frozenset({"diff", "handoff"})
    db.rollback()
    inputs = []
    fake = FakeAdapter(REGISTRY)

    class Capture:
        def run(self, data, output, stop):
            inputs.append(data)
            return fake.run(data, output, stop)

    run_jobs(engine, item.case.store, Capture())
    assert inputs[0].manager_note == item.ticket.guidance
    assert all(data.manager_note is None for data in inputs[1:])
    assert any(data.stage_id == "verify" and data.task_key == "TASK-001" for data in inputs[1:])
    assert db.scalar(select(t.manager_case.c.outcome)) == "resolved"


@pytest.mark.parametrize("reason", ["approval", "grant", "plan"])
def test_restart_refused_opens_owner_question(engine, db, action_case, monkeypatch, reason):
    from aegisflow.manager import carry_out as actions
    from aegisflow.orchestration.attempts import Refused

    item = action_case
    claimed = item.cycle._claim()
    with engine.begin() as conn:
        if reason == "approval":
            conn.execute(update(t.approval).values(active=False))
        elif reason == "plan":
            conn.execute(update(t.plan).values(digest="d" * 64))
    if reason == "grant":
        monkeypatch.setattr(
            actions, "authorize_extra_attempt", lambda *args, **kwargs: Refused(reason="retry_limit")
        )
    item.cycle._finish(claimed, ticket=item.ticket)
    request = db.execute(select(t.request)).one()
    case = db.execute(select(t.manager_case)).one()
    assert (request.status, request.blocked_reason) == ("blocked", "manager_question")
    assert request.blocked_reason != "manager_fixing"
    assert case.repair_run_id is None
    assert db.scalar(select(func.count()).select_from(t.retry_grant)) == 0
    assert (
        db.scalar(select(func.count()).select_from(t.stage_run).where(t.stage_run.c.status == "queued")) == 0
    )


@pytest.fixture
def route_action(engine, action_case, owner):
    from sqlalchemy import delete

    from aegisflow.orchestration.cli_scope import gate_scope
    from tests.api.test_gate_scope import profile
    from tests.orchestration.test_claim_route import account

    item = action_case
    for cli in ("claude", "codex"):
        profile(engine, cli)
    with engine.begin() as conn:
        first = account(conn)
        other = account(conn, "codex")
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.id == item.case.lease.attempt_id)
            .values(cli="claude", model="cheap")
        )
        conn.execute(
            insert(t.automatic_model).values(
                cli="claude", tier="strong", model="strong", revision=1, changed_by=owner
            )
        )
        conn.execute(
            insert(t.assignment).values(
                scope="stage",
                item=conn.scalar(select(t.stage_run.c.stage_id).where(t.stage_run.c.id == item.case.run)),
                level="",
                revision=1,
                changed_by=owner,
                choices=[
                    {"account_id": a, "model": m}
                    for a, m in ((first, "cheap"), (first, "strong"), (other, "cheap"))
                ],
            )
        )
        approval = dict(conn.execute(select(t.approval)).one()._mapping)
        plan = conn.execute(select(t.plan)).one()
        conn.execute(delete(t.approval))
        conn.execute(
            insert(t.approval).values(approval | gate_scope(conn, REGISTRY, plan, ("claude", "codex")))
        )
        conn.execute(update(t.request).values(extra_attempts=3))
    return item, first, other


@pytest.mark.parametrize("action", ["stronger_model", "other_cli"])
def test_manager_route_attempt_requeue_and_next_run(engine, db, route_action, action):
    from aegisflow.execution.adapter import StageResult
    from aegisflow.execution.fake_adapter import FakeAdapter
    from tests.orchestration.test_claim_route import policy

    item, _, _ = route_action
    ticket = item.ticket.model_copy(update={"action": action})
    item.cycle._finish(item.cycle._claim(), ticket=ticket)
    repair = db.scalar(select(t.manager_case.c.repair_run_id))
    assert repair is not None
    db.rollback()
    inputs = []
    fake = FakeAdapter(REGISTRY)

    class Capture:
        def run(self, data, output, stop):
            inputs.append(data)
            if len(inputs) == 1:
                return StageResult(error_kind=ErrorKind.TIMEOUT)
            return fake.run(data, output, stop)

    def no_wait():
        with engine.begin() as conn:
            conn.execute(update(t.stage_run).values(not_before=None))

    run_jobs(engine, item.case.store, Capture(), policy=policy(), on_job_done=no_wait)
    assert len(inputs) >= 3
    expected = (
        ("claude", "strong", "manager_stronger")
        if action == "stronger_model"
        else ("codex", "cheap", "manager_other_cli")
    )
    for data in inputs[:2]:
        assert data.run_id == repair
        assert (data.route.cli, data.route.model, data.route.reason) == expected
    assert inputs[0].attempt_id != inputs[1].attempt_id
    assert all(
        data.route is None or data.route.reason not in ("manager_stronger", "manager_other_cli")
        for data in inputs[2:]
    )
    assert db.scalar(select(t.manager_case.c.outcome)) == "resolved"


@pytest.mark.parametrize("action", ["stronger_model", "other_cli"])
@pytest.mark.parametrize("change", ["quota", "assignment", "busy", "signin"])
def test_manager_route_rechecks_availability(engine, db, route_action, action, change):
    from datetime import timedelta

    from aegisflow.orchestration.claim import NotClaimed, claim
    from tests.orchestration.test_claim_route import policy

    item, first, other = route_action
    item.cycle._finish(item.cycle._claim(), ticket=item.ticket.model_copy(update={"action": action}))
    repair = db.scalar(select(t.manager_case.c.repair_run_id))
    assert repair is not None
    db.rollback()
    with engine.begin() as conn:
        identity = first if action == "stronger_model" else other
        if change == "assignment":
            conn.execute(
                update(t.assignment).values(choices=[{"account_id": first, "model": "cheap"}], revision=2)
            )
        elif change == "quota":
            conn.execute(
                update(t.runtime_account)
                .where(t.runtime_account.c.id == identity)
                .values(quota_exhausted_at=item.case.at, next_try_at=item.case.at + timedelta(hours=1))
            )
        elif change == "signin":
            conn.execute(
                update(t.runtime_account)
                .where(t.runtime_account.c.id == identity)
                .values(needs_signin_at=item.case.at, needs_signin_code="auth")
            )
        else:
            from sqlalchemy import text

            conn.execute(
                update(t.runtime_account).where(t.runtime_account.c.id == identity).values(max_parallel=1)
            )
            conn.execute(
                text("SELECT pg_advisory_xact_lock(70421005, hashtext(:identity))"), {"identity": identity}
            )
        result = claim(
            conn,
            item.case.p,
            repair,
            "worker",
            registry=REGISTRY,
            policy=policy(),
            now=item.case.at + timedelta(seconds=1),
        )
        assert isinstance(result, NotClaimed)
        assert result.reason == {"quota": "quota", "busy": "busy"}.get(change, "manager_no_choice")
    assert db.scalar(select(func.count()).select_from(t.manager_case)) == 1
    assert db.scalar(select(t.request.c.status)) == ("running" if change in ("quota", "busy") else "blocked")


@pytest.mark.parametrize("action", ["back_to_task", "rerun_check", "prepare_environment"])
def test_manager_target_action_runs_and_resolves(engine, db, action_seed, action):
    from aegisflow.execution.adapter import StageResult
    from aegisflow.execution.fake_adapter import FakeAdapter
    from aegisflow.orchestration.outputs import adapter_outputs

    item = action_seed("browser_qa")
    if action == "prepare_environment":
        with engine.begin() as conn:
            conn.execute(update(t.request).values(extra_attempts=3))
    if action in ("rerun_check", "prepare_environment"):
        from tests.api.conftest import artifact_row

        with engine.begin() as conn:
            source = conn.execute(select(t.artifact).where(t.artifact.c.id == item.case.ids["plan"])).one()
            content = item.case.values["verify"]
            data = canonical_json(content)
            digest = item.case.store.write(data)
            values = artifact_row(
                item.case.p, item.case.r, source.stage_run_id, source.attempt_id, "verify", content=content
            )
            conn.execute(
                insert(t.artifact).values(
                    **(values | dict(sha256=digest, blob_sha256=digest, size_bytes=len(data)))
                )
            )
    ticket = item.ticket.model_copy(
        update={"action": action, "target_task": "TASK-001" if action == "back_to_task" else None}
    )
    before_head = db.scalar(select(t.request.c.head_sha))
    db.rollback()
    claimed = item.cycle._claim()
    item.cycle._finish(claimed, ticket=ticket)
    item.cycle._finish(claimed, ticket=ticket)
    row = db.execute(select(t.manager_case)).one()
    assert row.repair_run_id is not None
    run = db.execute(select(t.stage_run).where(t.stage_run.c.id == row.repair_run_id)).one()
    assert row.outcome == "pending"
    assert db.scalar(select(func.count()).select_from(t.retry_grant)) == 1
    assert db.scalar(select(t.request.c.head_sha)) == before_head
    if action == "back_to_task":
        assert run.task_id == item.case.task
        assert adapter_outputs(REGISTRY.stages[run.stage_id], "feature") == frozenset({"diff", "handoff"})
    else:
        assert run.stage_id == "browser_qa" and run.task_id is None
        assert db.scalar(select(t.task.c.status)) == "completed"
    db.rollback()
    inputs = []
    fake = FakeAdapter(REGISTRY)

    class Capture:
        def run(self, data, output, stop):
            inputs.append(data)
            if action == "prepare_environment" and len(inputs) == 1:
                return StageResult(error_kind=ErrorKind.TIMEOUT)
            return fake.run(data, output, stop)

    def no_wait():
        with engine.begin() as conn:
            conn.execute(update(t.stage_run).values(not_before=None))

    run_jobs(engine, item.case.store, Capture(), on_job_done=no_wait)
    assert inputs[0].run_id == row.repair_run_id
    assert inputs[0].manager_note == ticket.guidance
    assert inputs[0].fresh_environment is (action == "prepare_environment")
    if action == "prepare_environment":
        assert inputs[1].run_id == row.repair_run_id
        assert inputs[0].attempt_id != inputs[1].attempt_id
        assert inputs[0].head_sha == inputs[1].head_sha == before_head
        assert inputs[1].fresh_environment
    assert all(not data.fresh_environment for data in inputs if data.run_id != row.repair_run_id)
    kinds = {kind for data in inputs for kind in adapter_outputs(REGISTRY.stages[data.stage_id], "feature")}
    assert {"browser_qa", "security", "review"} <= kinds
    assert ({"diff", "verify"} <= kinds) == (action == "back_to_task")
    assert db.scalar(select(t.manager_case.c.outcome)) == "resolved"
    unstable = [
        event for event in db.execute(select(t.event)).all() if event.payload.get("code") == "check_unstable"
    ]
    assert len(unstable) == int(action == "rerun_check")
    assert all(ticket.guidance not in str(value) for value in db.scalars(select(t.event.c.payload)))


def test_back_to_task_changed_target_asks_owner(engine, db, action_seed):
    item = action_seed("browser_qa")
    claimed = item.cycle._claim()
    ticket = item.ticket.model_copy(update={"action": "back_to_task", "target_task": "TASK-001"})
    with engine.begin() as conn:
        conn.execute(update(t.task).values(status="queued"))
    item.cycle._finish(claimed, ticket=ticket)
    assert db.scalar(select(func.count()).select_from(t.retry_grant)) == 0
    assert db.scalar(select(t.request.c.blocked_reason)) == "manager_question"
    assert db.scalar(select(t.manager_case.c.action)) == "ask_owner"


@pytest.mark.parametrize("action", ["rerun_check", "back_to_task"])
def test_carry_out_rechecks_run_and_target_status(engine, db, action_seed, action):
    from aegisflow.manager.carry_out import carry_out

    item = action_seed("browser_qa")
    with engine.begin() as conn:
        conn.execute(update(t.request).values(blocked_reason="manager_fixing", extra_attempts=0))
        if action == "rerun_check":
            conn.execute(
                update(t.stage_run).where(t.stage_run.c.id == item.case.run).values(status="succeeded")
            )
        else:
            conn.execute(update(t.task).values(status="queued"))
            conn.execute(update(t.manager_case).values(ticket={"target_task": "TASK-001"}))
        case = conn.execute(select(t.manager_case)).one()
        request = conn.execute(select(t.request)).one()
        before = conn.scalar(select(func.count()).select_from(t.stage_run))
        carry_out(conn, case, SimpleNamespace(action=action), request, item.case.at, REGISTRY)
        assert conn.scalar(select(t.request.c.blocked_reason)) == "manager_question"
        assert (
            conn.scalar(
                select(func.count())
                .select_from(t.manager_question)
                .where(t.manager_question.c.closed_at.is_(None))
            )
            == 1
        )
        assert conn.scalar(select(func.count()).select_from(t.stage_run)) == before
        assert conn.scalar(select(func.count()).select_from(t.retry_grant)) == 0


@pytest.mark.parametrize("target_key", ["TASK-001", "TASK-000"])
def test_back_to_task_supersedes_suffix_including_independent_task(engine, db, action_seed, target_key):
    from aegisflow.api.decisions import request_steps
    from aegisflow.contracts.artifacts import Plan, digest_of

    item = action_seed("browser_qa")
    ids = {key: uuid4().hex for key in ("TASK-000", "TASK-002", "TASK-003")}
    ids["TASK-001"] = item.case.task
    with engine.begin() as conn:
        plan_row = conn.execute(select(t.plan)).one()
        plan = Plan.model_validate(plan_row.payload)
        original = plan.tasks[0]
        plan = plan.model_copy(
            update={
                "tasks": tuple(
                    original.model_copy(
                        update={
                            "key": key,
                            "ui": original.ui if key == "TASK-001" else None,
                            "touches_ui": key == "TASK-001",
                            "depends_on": ("TASK-001",) if key == "TASK-003" else (),
                        }
                    )
                    for key in sorted(ids)
                )
            }
        )
        plan = plan.model_copy(update={"digest": digest_of(plan, {"digest"})})
        conn.execute(update(t.plan).values(payload=plan.model_dump(mode="json"), digest=plan.digest))
        conn.execute(update(t.approval).values(digest=plan.digest))
        for key, task_id in ids.items():
            if key != "TASK-001":
                conn.execute(
                    insert(t.task).values(
                        project_id=item.case.p,
                        request_id=item.case.r,
                        id=task_id,
                        key=key,
                        title="Task",
                        status="completed",
                        revision=1,
                        token_estimate=10,
                    )
                )
        request = conn.execute(select(t.request)).one()
        steps = request_steps(conn, REGISTRY, request)
        failed_index = next(i for i, step in enumerate(steps) if step.stage_id == "browser_qa")
        conn.execute(update(t.request).values(cursor=failed_index))
        conn.execute(
            update(t.stage_run).where(t.stage_run.c.id == item.case.run).values(step_index=failed_index)
        )
        old = {}
        for index, step in enumerate(steps):
            if step.task_key is None or step.skipped:
                continue
            run_id = uuid4().hex
            old[index] = run_id
            conn.execute(
                insert(t.stage_run).values(
                    project_id=item.case.p,
                    request_id=item.case.r,
                    id=run_id,
                    stage_id=step.stage_id,
                    scope="task",
                    task_id=ids[step.task_key],
                    step_index=index,
                    plan_version=1,
                    status="succeeded",
                    revision=1,
                )
            )
        report = conn.execute(
            select(t.artifact).where(
                t.artifact.c.stage_run_id == item.case.run, t.artifact.c.kind == "browser_qa"
            )
        ).one()
        content = report.content | {"criteria": [dict(id="app", result="fail", note="TS2322 src/app.py")]}
        conn.execute(update(t.artifact).where(t.artifact.c.id == report.id).values(content=content))
    ticket = item.ticket.model_copy(update={"action": "back_to_task", "target_task": target_key})
    item.cycle._finish(item.cycle._claim(), ticket=ticket)
    case = db.execute(select(t.manager_case)).one()
    assert case.repair_run_id is not None
    run = db.execute(select(t.stage_run).where(t.stage_run.c.id == case.repair_run_id)).one()
    assert run.task_id == ids[target_key]
    assert run.step_index == min(
        i for i, step in enumerate(steps) if step.task_key == target_key and not step.skipped
    )
    for index, run_id in old.items():
        reason = db.scalar(select(t.stage_run.c.reason).where(t.stage_run.c.id == run_id))
        assert (reason == "superseded") == (index >= run.step_index)
    statuses = dict(db.execute(select(t.task.c.key, t.task.c.status)).all())
    assert statuses == {
        "TASK-000": "completed" if target_key == "TASK-001" else "queued",
        "TASK-001": "queued",
        "TASK-002": "queued",
        "TASK-003": "queued",
    }
    assert db.scalar(select(t.stage_run.c.reason).where(t.stage_run.c.id == item.case.run)) == "superseded"

    from aegisflow.orchestration.repair import repair_round

    request = db.execute(select(t.request)).one()
    round_ = repair_round(db, request, run)
    assert round_ is not None
    assert target_key in round_[3]


@pytest.fixture
def request_journey(engine, route_action):
    import json

    from aegisflow.ask_manager import provider
    from aegisflow.contracts.usage import UsageRecord
    from aegisflow.execution.fake_adapter import FakeAdapter
    from tests.orchestration.test_claim_route import policy

    item, account_id, _ = route_action
    with engine.begin() as conn:
        conn.execute(update(t.request).values(extra_attempts=4))
    answers = []
    inputs = []
    actions = ["retry_with_guidance", "stronger_model"]
    fake = FakeAdapter(REGISTRY)
    account = SimpleNamespace(id=account_id, model="strong", kind="api_key", cli="claude")

    def ask(*args, **kwargs):
        value = payload(actions[len(answers)])
        value["evidence"][0]["source"] = "history"
        value["guidance"] = "Read src/app.py and implement the accepted task."
        answers.append(value["action"])
        return provider.Answered(
            text=json.dumps(value),
            truncated=False,
            usage=UsageRecord(
                provider="anthropic",
                model=account.model,
                adapter_namespace="ask_manager",
                adapter_call_key=kwargs["call_id"],
                input_total=20,
                output_total=10,
            ),
        )

    item.cycle.pick = lambda conn, **kwargs: account
    item.cycle.call = ask

    class Stages:
        error: ErrorKind | None = ErrorKind.NO_CHANGE

        def run(self, data, output, stop):
            from aegisflow.execution.adapter import StageResult

            inputs.append(data)
            if self.error is not None:
                return StageResult(error_kind=self.error)
            return fake.run(data, output, stop)

    stages = Stages()
    return SimpleNamespace(
        item=item, answers=answers, inputs=inputs, stages=stages, policy=policy(), actions=actions
    )


def test_request_guidance_then_stronger_reaches_pr_gate(engine, db, request_journey):
    journey = request_journey
    item = journey.item
    assert item.cycle.run()
    assert db.scalar(select(t.request.c.status)) == "running"
    db.rollback()
    run_jobs(engine, item.case.store, journey.stages, policy=journey.policy)
    assert db.scalar(select(t.request.c.blocked_reason)) == "manager_fixing"
    assert db.scalar(select(t.manager_case.c.outcome).where(t.manager_case.c.action.is_not(None))) == (
        "failed_again"
    )
    db.rollback()
    assert item.cycle.run()
    assert journey.answers == ["retry_with_guidance", "stronger_model"]
    assert db.scalar(select(t.request.c.status)) == "running"
    db.rollback()
    journey.stages.error = None
    run_jobs(engine, item.case.store, journey.stages, policy=journey.policy)
    request = db.execute(select(t.request)).one()
    assert (request.status, request.blocked_reason) == ("pr_open", None)
    assert (
        db.scalar(select(t.stage_run.c.stage_id).where(t.stage_run.c.status == "waiting_approval"))
        == "gate_pr"
    )
    rows = db.execute(select(t.manager_case).order_by(t.manager_case.c.created_at)).all()
    assert [(r.action, r.outcome) for r in rows] == [
        ("retry_with_guidance", "failed_again"),
        ("stronger_model", "resolved"),
    ]
    assert journey.inputs[0].manager_note == journey.inputs[1].manager_note
    assert journey.inputs[1].route.model == "strong"
    assert journey.inputs[1].route.reason == "manager_stronger"
    assert all(data.manager_note is None for data in journey.inputs[2:])
    passed = db.execute(select(t.stage_run).where(t.stage_run.c.status == "succeeded")).all()
    assert {"verify", "security", "review"} <= {run.stage_id for run in passed}
    assert db.scalar(select(t.task.c.status)) == "completed"
    grants = db.execute(select(t.retry_grant).where(t.retry_grant.c.cause == "manager")).all()
    assert len(grants) == 2 and {g.stage_run_id for g in grants} == {r.repair_run_id for r in rows}
    assert request.extra_attempts == 4
    assert db.scalar(select(func.count()).select_from(t.manager_call)) == 2
    assert (
        db.scalar(select(func.count()).select_from(t.reservation).where(t.reservation.c.status == "held"))
        == 0
    )
    db.rollback()
    assert not item.cycle.run()


def test_switch_off_during_repair_finishes_attempt_and_stops(engine, db, request_journey):
    journey = request_journey
    item = journey.item
    assert item.cycle.run()
    repair = db.scalar(select(t.manager_case.c.repair_run_id))
    assert repair is not None
    db.rollback()
    original = journey.stages.run

    def switch_off(data, output, stop):
        with engine.begin() as conn:
            conn.execute(
                insert(t.safe_setting).values(
                    key="manager_fix", value={"enabled": False}, revision=1, changed_by="test"
                )
            )
        return original(data, output, stop)

    journey.stages.run = switch_off
    run_jobs(engine, item.case.store, journey.stages, policy=journey.policy)
    attempt = db.execute(select(t.attempt).where(t.attempt.c.stage_run_id == repair)).one()
    assert attempt.ended_at is not None and attempt.outcome == "failed" and not attempt.holds_write
    request = db.execute(select(t.request)).one()
    assert (request.status, request.blocked_reason) == ("failed", "retry_limit")
    assert db.scalar(select(func.count()).select_from(t.manager_case)) == 1
    assert db.scalar(select(t.manager_case.c.outcome)) == "failed_again"
    db.rollback()
    assert not item.cycle.run()
    assert journey.answers == ["retry_with_guidance"]


@pytest.mark.parametrize("limit,cause", [("perTask", "per_task"), ("perRequest", "per_request")])
def test_request_manager_limit_opens_question(engine, db, request_journey, limit, cause):
    journey = request_journey
    item = journey.item
    with engine.begin() as conn:
        conn.execute(
            insert(t.safe_setting).values(key="manager_fix", value={limit: 1}, revision=1, changed_by="test")
        )
    assert item.cycle.run()
    assert db.scalar(select(t.request.c.status)) == "running"
    db.rollback()
    journey.stages.error = ErrorKind.ENVIRONMENT_MISSING
    run_jobs(engine, item.case.store, journey.stages, policy=journey.policy)
    request = db.execute(select(t.request)).one()
    assert (request.status, request.blocked_reason) == ("blocked", "manager_question")
    assert db.scalar(select(func.count()).select_from(t.manager_case)) == 2
    assert (
        db.scalar(select(t.manager_case.c.outcome).where(t.manager_case.c.action.is_not(None)))
        == "failed_again"
    )
    assert db.scalar(select(t.manager_question.c.id)) is not None
    stopped = db.execute(
        select(t.manager_decision).where(t.manager_decision.c.code == "manager_case_stopped")
    ).one()
    assert stopped.cause == cause and stopped.action == "stopped"
    assert (
        db.scalar(select(func.count()).select_from(t.retry_grant).where(t.retry_grant.c.cause == "manager"))
        == 1
    )
    db.rollback()
    assert not item.cycle.run()
    assert journey.answers == ["retry_with_guidance"]


@pytest.mark.parametrize("action_case", ["verify"], indirect=True)
@pytest.mark.parametrize("action", ["stronger_model", "other_cli"])
def test_failed_check_changes_route_of_its_code_repair(engine, db, route_action, action):
    from datetime import timedelta

    from aegisflow.execution.fake_adapter import FakeAdapter
    from tests.orchestration.test_claim_route import policy

    item, _, _ = route_action
    source_run, source_attempt = uuid4().hex, uuid4().hex
    with engine.begin() as conn:
        conn.execute(update(t.request).values(extra_attempts=4))
        conn.execute(update(t.assignment).values(item="implement"))
        conn.execute(
            update(t.attempt).where(t.attempt.c.id == item.case.lease.attempt_id).values(cli=None, model=None)
        )
        conn.execute(
            insert(t.stage_run).values(
                project_id=item.case.p,
                request_id=item.case.r,
                id=source_run,
                stage_id="implement",
                scope="task",
                task_id=item.case.task,
                step_index=item.case.index - 1,
                plan_version=1,
                status="succeeded",
                revision=1,
                queued_at=item.case.at - timedelta(seconds=2),
            )
        )
        conn.execute(
            insert(t.attempt).values(
                project_id=item.case.p,
                request_id=item.case.r,
                id=source_attempt,
                stage_run_id=source_run,
                generation=1,
                policy_epoch=0,
                ended_at=item.case.at - timedelta(seconds=1),
                outcome="passed",
                cli="claude",
                model="cheap",
            )
        )
    result = item.cycle._finish(item.cycle._claim(), ticket=item.ticket.model_copy(update={"action": action}))
    assert result is None
    case = db.execute(select(t.manager_case)).one()
    assert case.repair_run_id is not None
    assert case.outcome == "pending"
    db.rollback()
    inputs = []
    fake = FakeAdapter(REGISTRY)

    class Capture:
        def run(self, data, output, stop):
            inputs.append(data)
            return fake.run(data, output, stop)

    run_jobs(engine, item.case.store, Capture(), policy=policy())
    assert inputs[0].stage_id == "implement"
    expected = ("claude", "strong") if action == "stronger_model" else ("codex", "cheap")
    assert (inputs[0].route.cli, inputs[0].route.model) == expected
    assert any(data.stage_id == "verify" for data in inputs[1:])
    assert db.scalar(select(t.manager_case.c.outcome)) == "resolved"
