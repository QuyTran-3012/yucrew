"""Câu hỏi bền vững và phản hồi có điều kiện của chủ dự án."""

import ast
from pathlib import Path

import pytest
from sqlalchemy import insert, select, update

from aegisflow.db import tables as t
from tests.orchestration.conftest import plan_design_bundle

pytest_plugins = ("tests.orchestration.test_manager_cycle", "tests.orchestration.test_manager_action")


@pytest.fixture
def approved_cycle_case(engine, cycle_case, owner):
    from uuid import uuid4

    case = cycle_case.case
    with engine.begin() as conn:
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
    return cycle_case


def test_ask_owner_persists_ticket_and_blocks(engine, db, approved_cycle_case):
    cycle_case = approved_cycle_case
    assert cycle_case.cycle.run()
    assert db.scalar(select(t.request.c.blocked_reason)) == "manager_question"
    question = db.execute(select(t.manager_question)).one()
    assert question.payload["stuck"] == "blocked"
    assert question.payload["question"] == "Choose?"
    assert len(question.payload["options"]) == 2
    assert question.payload["tried"] == []
    assert question.closed_at is None


def stop_codes():
    root = Path(__file__).resolve().parents[2] / "aegisflow/manager"
    from aegisflow.contracts.entities import ErrorKind

    codes = {kind.value for kind in ErrorKind}
    for name in ("cycle.py", "decide.py", "ticket.py", "carry_out.py", "cases.py", "question.py"):
        tree = ast.parse((root / name).read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Tuple) and isinstance(node.value, ast.Tuple):
                        for key, value in zip(target.elts, node.value.elts, strict=True):
                            if isinstance(key, ast.Name) and key.id == "code":
                                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                                    codes.add(value.value)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                values = node.args[:1] if node.func.id == "Halt" else []
                if node.func.id in ("Refused", "TicketFailure", "open_question"):
                    for kw in node.keywords:
                        if kw.arg == "code":
                            values.append(kw.value)
                for value in values:
                    codes.update(
                        child.value
                        for child in ast.walk(value)
                        if isinstance(child, ast.Constant) and isinstance(child.value, str)
                    )
    for name in ("claim.py", "schedule.py", "recovery.py", "relay.py", "agent_runtime.py", "quota_wait.py"):
        tree = ast.parse((root.parent / "orchestration" / name).read_text())
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "block_request"
            ):
                if (
                    len(node.args) > 2
                    and isinstance(node.args[2], ast.Constant)
                    and isinstance(node.args[2].value, str)
                ):
                    codes.add(node.args[2].value)
    return sorted(codes)


@pytest.mark.parametrize("code", stop_codes())
def test_every_stop_code_asks_without_a_model(engine, db, cycle_case, code):
    item = cycle_case
    if code == "busy":
        from datetime import timedelta

        from aegisflow.ask_manager import provider

        item.cycle.pick = lambda conn, **kwargs: provider.Unavailable(code="busy")
        assert item.cycle.run()
        item.clock[0] += timedelta(minutes=15)
    claimed = item.cycle._claim()
    if code == "request_changed":
        with engine.begin() as conn:
            conn.execute(update(t.request).values(status="cancelled"))
    item.cycle._finish(claimed, code=code)
    if code in {"disabled", "request_changed"}:
        assert db.scalar(select(t.request.c.blocked_reason)) != "manager_question"
    else:
        assert db.scalar(select(t.request.c.blocked_reason)) == "manager_question"
        question = db.execute(select(t.manager_question)).one()
        assert question.payload["stuck"] == code
        assert [o["id"] for o in question.payload["options"]] == ["retry", "replan", "cancel"]
    assert not item.calls


@pytest.fixture
def owner_question(engine, db, cycle_case, owner, clock):
    from types import SimpleNamespace
    from typing import cast

    from aegisflow.api.commands import CommandContext
    from aegisflow.api.sessions import Actor, SessionStore
    from aegisflow.db.engine import etag_of

    item = cycle_case
    clock.now = item.clock[0]
    assert item.cycle.run()
    with engine.begin() as conn:
        conn.execute(insert(t.project_member).values(project_id=item.case.p, actor_id=owner))
        question = conn.execute(select(t.manager_question)).one()
    ctx = CommandContext(
        engine=engine,
        sessions=cast(SessionStore, SimpleNamespace(clock=lambda: item.clock[0])),
        token="test",
        actor=Actor(id=owner, kind="owner"),
        project_id=item.case.p,
        idempotency_key="answer",
        if_match=etag_of(question.id, question.revision),
        trace_id="test",
    )
    return item, question, ctx


@pytest.mark.parametrize("choice", ["option", "text", "replan"])
def test_answer_routes_and_grants_only_task_tries(engine, db, owner_question, choice):
    from aegisflow.api.commands import Recorded, Stale
    from aegisflow.manager.answer import ManagerAnswer, answer
    from tests.orchestration.conftest import REGISTRY

    item, question, ctx = owner_question
    options = question.payload["options"]
    body = ManagerAnswer(
        questionId=question.id,
        revision=question.revision,
        optionId=None if choice == "text" else options[choice == "replan"]["id"],
        text="Try the focused fix" if choice == "text" else None,
    )
    before = db.execute(select(t.request)).one()
    db.rollback()
    # Duyệt plan bằng fixture hiện có, không cấp quyền từ lựa chọn.
    from uuid import uuid4

    with engine.begin() as conn:
        plan = conn.execute(select(t.plan)).one()
        conn.execute(
            insert(t.gate).values(
                project_id=item.case.p,
                request_id=item.case.r,
                gate_run_id=item.case.run,
                kind="plan",
                target_revision=1,
                revision=1,
                digest=plan.digest,
                design_bundle=plan_design_bundle(conn, item.case.p, item.case.r),
                blockers=[],
            )
        )
        conn.execute(
            insert(t.approval).values(
                project_id=item.case.p,
                request_id=item.case.r,
                id=uuid4().hex,
                gate_run_id=item.case.run,
                gate="plan",
                target_id=item.case.r,
                revision=1,
                digest=plan.digest,
                design_bundle=plan_design_bundle(conn, item.case.p, item.case.r),
                decision="approved",
                actor_id=ctx.actor.id,
            )
        )
    with engine.begin() as conn:
        result = answer(conn, ctx, item.case.r, body, REGISTRY)
        assert isinstance(result, Recorded)
    current = db.execute(select(t.request)).one()
    assert current.status == ("planning" if choice == "replan" else "running")
    assert current.extra_attempts == before.extra_attempts
    row = db.execute(select(t.manager_question)).one()
    assert row.answered_at is not None and row.closed_at is not None
    assert row.remaining_tries == 3
    assert row.feedback is not None
    assert db.scalar(select(t.retry_grant.c.cause).where(t.retry_grant.c.cause == "owner")) == "owner"
    db.rollback()
    with engine.begin() as conn:
        assert isinstance(answer(conn, ctx, item.case.r, body, REGISTRY), Stale)


@pytest.mark.parametrize("reason", ["owner_cancel", "owner_pause", "owner_retry", "owner_plan"])
def test_owner_action_closes_question(engine, db, owner_question, reason):
    from aegisflow.manager.cases import close_open

    item, question, ctx = owner_question
    with engine.begin() as conn:
        close_open(conn, item.case.p, item.case.r, reason, item.clock[0])
    row = db.execute(select(t.manager_question)).one()
    assert row.closed_at is not None and row.revision > question.revision


@pytest.mark.parametrize(
    "text", ["raise token limit", "raise money limit", "skip tests", "approve plan", "edit other/file.py"]
)
def test_model_option_never_grants_privileges(engine, db, cycle_case, text):
    import json
    from copy import deepcopy

    from tests.manager.test_ticket import payload

    item = cycle_case

    def malicious(*args, **kwargs):
        value = deepcopy(payload("ask_owner"))
        value["evidence"][0]["source"] = "history"
        value["question"]["options"][0] = {"label": text, "effect": text, "changes_plan": False}
        return item.answer(*args, **kwargs).model_copy(update={"text": json.dumps(value)})

    item.cycle.call = malicious
    item.cycle.run()
    row = db.execute(select(t.manager_question)).one()
    assert [o["id"] for o in row.payload["options"]] == ["retry", "replan", "cancel"]
    assert not db.scalar(select(t.approval.c.id))


def test_saving_new_plan_closes_question(engine, db, owner_question):
    from types import SimpleNamespace
    from typing import cast

    from aegisflow.api.artifacts import PreparedArtifact
    from aegisflow.orchestration.commit import _save_plan
    from tests.orchestration.conftest import REGISTRY

    item, question, _ = owner_question
    with engine.begin() as conn:
        current = conn.execute(select(t.request)).one()
        artifact = conn.execute(select(t.artifact).where(t.artifact.c.kind == "plan")).one()
        value = dict(artifact.content)
        value["version"] = 2
        output = SimpleNamespace(ref=SimpleNamespace(kind="plan", id=artifact.id), content=value)
        _save_plan(conn, current, (cast(PreparedArtifact, output),), REGISTRY)
    assert db.scalar(select(t.manager_question.c.closed_at)) is not None


def test_runtime_still_unknown_after_fifteen_minutes_asks(engine, db, cycle_case):
    from datetime import timedelta

    item = cycle_case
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
                container_name="question-test",
            )
        )
    assert not item.cycle.run()
    assert db.scalar(select(t.manager_question.c.id)) is None
    db.rollback()
    item.clock[0] += timedelta(minutes=15)
    assert item.cycle.run()
    assert db.scalar(select(t.request.c.blocked_reason)) == "manager_question"
    assert not item.calls


def test_blocked_repair_asks_instead_of_silent_stop(engine, db, owner, action_seed):
    from aegisflow.orchestration.schedule import block_request

    item = action_seed()
    item.cycle._finish(item.cycle._claim(), ticket=item.ticket)
    with engine.begin() as conn:
        current = conn.execute(select(t.request)).one()
        block_request(conn, current, "manager_no_choice", item.case.at)
    assert db.scalar(select(t.request.c.blocked_reason)) == "manager_question"
    assert db.execute(select(t.manager_question)).one().payload["stuck"] == "manager_no_choice"


def test_fixed_question_stores_codes_without_translated_words(engine, db, cycle_case):
    item = cycle_case
    item.cycle._finish(item.cycle._claim(), code="no_account")
    row = db.execute(select(t.manager_question)).one()
    assert row.code == "no_account"
    assert row.payload["question"] == "manager_question"
    assert [(o["id"], o["label"], o["effect"]) for o in row.payload["options"]] == [
        (code, code, code) for code in ("retry", "replan", "cancel")
    ]


@pytest.mark.parametrize("action", ["ask_owner", "split_tasks"])
def test_switch_off_before_carry_out_updates_revision(engine, db, cycle_case, action):
    from datetime import timedelta

    from aegisflow.manager.carry_out import carry_out
    from aegisflow.manager.decide import Accepted
    from tests.manager.test_ticket import payload
    from tests.orchestration.conftest import REGISTRY

    item = cycle_case
    at = item.clock[0] + timedelta(seconds=1)
    with engine.begin() as conn:
        current = conn.execute(select(t.request)).one()
        case = conn.execute(select(t.manager_case)).one()
        conn.execute(update(t.manager_case).values(ticket=payload("ask_owner")))
        conn.execute(
            insert(t.safe_setting).values(
                key="manager_fix", value={"enabled": False}, revision=1, changed_by="test"
            )
        )
        carry_out(conn, case, Accepted(action=action), current, at, REGISTRY)
    row = db.execute(select(t.request)).one()
    assert row.revision == current.revision + 1
    assert row.updated_at == at
    assert row.blocked_reason == case.blocked_reason
    assert db.scalar(select(t.manager_question.c.id)) is None


@pytest.mark.parametrize("action", ["pause", "cancel", "retry-task"])
def test_owner_control_closes_and_answer_is_stale(
    engine, db, owner_question, client, signed_in, clock, action
):
    from aegisflow.db.engine import etag_of

    item, q, _ = owner_question
    clock.now = item.clock[0]
    current = db.execute(select(t.request)).one()
    task = db.execute(select(t.task)).one()
    db.rollback()
    root = f"/api/v1/projects/{item.case.p}/requests/{item.case.r}"
    url = (
        f"{root}/{action}"
        if action != "retry-task"
        else f"/api/v1/projects/{item.case.p}/tasks/{task.id}/retry"
    )
    revision = current.revision if action != "retry-task" else task.revision
    id_ = current.id if action != "retry-task" else task.id
    result = client.post(
        url,
        json={"revision": revision},
        headers=signed_in | {"If-Match": etag_of(id_, revision), "Idempotency-Key": action},
    )
    assert result.status_code == 200, result.json()
    assert db.scalar(select(t.manager_question.c.closed_at)) is not None
    assert client.get(f"{root}/manager").json()["question"] is None
    stale = client.post(
        f"{root}/manager/answer",
        json={"questionId": q.id, "revision": q.revision, "optionId": "option-1", "text": None},
        headers=signed_in | {"If-Match": etag_of(q.id, q.revision), "Idempotency-Key": "stale-answer"},
    )
    assert stale.status_code == 412
    assert stale.json()["code"] == "stale_revision"


@pytest.mark.parametrize("kind", ["foreign", "manager", "worker"])
def test_answer_requires_owner_and_project(engine, db, owner_question, kind):
    from dataclasses import replace

    from aegisflow.api.errors import ApiError
    from aegisflow.api.sessions import Actor
    from aegisflow.manager.answer import ManagerAnswer, answer
    from tests.orchestration.conftest import REGISTRY

    item, q, ctx = owner_question
    ctx = replace(
        ctx,
        actor=Actor(
            id="unrelated" if kind == "foreign" else ctx.actor.id, kind="owner" if kind == "foreign" else kind
        ),
    )
    body = ManagerAnswer(questionId=q.id, revision=q.revision, optionId="option-1", text=None)
    with engine.begin() as conn, pytest.raises(ApiError) as caught:
        answer(conn, ctx, item.case.r, body, REGISTRY)
    assert caught.value.status == (404 if kind == "foreign" else 403)
    assert db.scalar(select(t.manager_question.c.closed_at)) is None


@pytest.mark.parametrize("text", ["", " ", "x" * 1001])
def test_invalid_answer_text_is_rejected(text):
    from pydantic import ValidationError

    from aegisflow.manager.answer import ManagerAnswer

    with pytest.raises(ValidationError):
        ManagerAnswer(questionId="q", revision=1, optionId=None, text=text)


def test_fallback_uses_codes_not_synthetic_model_words(engine, db, approved_cycle_case):
    from aegisflow.manager.decide import owner_ticket

    item = approved_cycle_case
    item.cycle._finish(item.cycle._claim(), ticket=owner_ticket("no_choice"), fallback_code="no_choice")
    row = db.execute(select(t.manager_question)).one()
    assert row.code == "no_choice"
    assert row.payload["question"] == "manager_question"


@pytest.fixture
def approved_owner_question(engine, db, action_seed, owner, clock, request):
    from aegisflow.manager.ticket import Ticket
    from tests.manager.test_ticket import payload
    from tests.orchestration.conftest import REGISTRY

    if getattr(request, "param", None) == "request-check":
        stage_id = next(
            key
            for key, stage in REGISTRY.stages.items()
            if stage.scope == "request" and any(output.name == "browser_qa" for output in stage.outputs)
        )
        item = action_seed(stage_id)
    else:
        item = action_seed()
    clock.now = item.case.at
    with engine.begin() as conn:
        conn.execute(insert(t.project_member).values(project_id=item.case.p, actor_id=owner))
    ticket = Ticket.model_validate(payload("ask_owner"))
    item.cycle._finish(item.cycle._claim(), ticket=ticket)
    return item, db.execute(select(t.manager_question)).one()


def test_http_answer_replays_and_passes_owner_feedback(
    engine, db, approved_owner_question, client, signed_in
):
    from aegisflow.db.engine import etag_of
    from aegisflow.execution.fake_adapter import FakeAdapter
    from tests.orchestration.conftest import REGISTRY, run_jobs

    item, q = approved_owner_question
    url = f"/api/v1/projects/{item.case.p}/requests/{item.case.r}/manager/answer"
    headers = signed_in | {"If-Match": etag_of(q.id, q.revision), "Idempotency-Key": "owner-answer"}
    body = {"questionId": q.id, "revision": q.revision, "optionId": None, "text": "Use the focused repair"}
    missing = client.post(url, json=body, headers=signed_in | {"Idempotency-Key": "no-etag"})
    assert missing.status_code == 428
    response = client.post(url, json=body, headers=headers)
    assert response.status_code == 200, response.json()
    current = db.execute(select(t.request)).one()
    assert response.json() == {"revision": current.revision}
    replay = client.post(url, json=body, headers=headers)
    assert replay.json() == response.json()
    assert len(db.execute(select(t.retry_grant).where(t.retry_grant.c.cause == "owner")).all()) == 1
    event = db.scalar(select(t.event.c.payload).where(t.event.c.type == "manager.answered"))
    assert event["perTask"] == 3 and body["text"] not in str(event)
    db.rollback()
    inputs = []
    fake = FakeAdapter(REGISTRY)

    class Capture:
        def run(self, data, output, stop):
            inputs.append(data)
            return fake.run(data, output, stop)

    assert run_jobs(engine, item.case.store, Capture())
    assert inputs[0].owner_feedback.comment == body["text"]
    assert inputs[0].manager_note is None
    assert all(data.owner_feedback is None for data in inputs[1:])


def test_repair_runtime_unknown_waits_then_asks(engine, db, action_seed):
    from datetime import timedelta

    from aegisflow.orchestration.schedule import block_request

    item = action_seed()
    item.cycle._finish(item.cycle._claim(), ticket=item.ticket)
    at = item.case.at
    item.cycle.clock = lambda: at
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
                container_name="question-test",
            )
        )
        current = conn.execute(select(t.request)).one()
        block_request(conn, current, "reconciliation_required", at)
    assert db.scalar(select(t.manager_question.c.id)) is None
    assert not item.cycle.run()
    db.rollback()
    at += timedelta(minutes=15)
    assert item.cycle.run()
    assert db.scalar(select(t.manager_question.c.code)) == "reconciliation_required"
    from aegisflow.manager.question import close_questions

    db.rollback()
    with engine.begin() as conn:
        close_questions(conn, item.case.p, item.case.r, "owner_retry", at)
        conn.execute(update(t.request).values(blocked_reason="reconciliation_required", updated_at=at))
    at += timedelta(minutes=15)
    assert not item.cycle.run()


@pytest.mark.parametrize(
    "instruction",
    [
        "raise token limit",
        "raise money limit",
        "skip tests",
        "approve plan",
        "edit other/file.py",
    ],
)
def test_answer_does_not_execute_model_option_instructions(
    engine, db, approved_owner_question, client, signed_in, instruction
):
    from aegisflow.db.engine import etag_of

    item, q = approved_owner_question
    with engine.begin() as conn:
        payload = dict(q.payload)
        payload["options"][0] = payload["options"][0] | {"label": instruction, "effect": instruction}
        conn.execute(update(t.manager_question).values(payload=payload))
        plan_before = conn.execute(select(t.plan)).one()
        approvals_before = conn.execute(select(t.approval)).all()
        budgets_before = conn.execute(select(t.budget_fund)).all()
        settings_before = conn.execute(select(t.safe_setting)).all()
        checks_before = conn.execute(
            select(t.stage_run.c.id, t.stage_run.c.status)
            .where(t.stage_run.c.status.in_(("succeeded", "skipped")))
            .order_by(t.stage_run.c.id)
        ).all()
    result = client.post(
        f"/api/v1/projects/{item.case.p}/requests/{item.case.r}/manager/answer",
        json={"questionId": q.id, "revision": q.revision, "optionId": "option-1", "text": None},
        headers=signed_in | {"If-Match": etag_of(q.id, q.revision), "Idempotency-Key": "option-answer"},
    )
    assert result.status_code == 200, result.json()
    assert db.execute(select(t.plan)).one() == plan_before
    assert db.execute(select(t.approval)).all() == approvals_before
    assert db.execute(select(t.budget_fund)).all() == budgets_before
    assert db.execute(select(t.safe_setting)).all() == settings_before
    assert (
        db.execute(
            select(t.stage_run.c.id, t.stage_run.c.status)
            .where(t.stage_run.c.status.in_(("succeeded", "skipped")))
            .order_by(t.stage_run.c.id)
        ).all()
        == checks_before
    )
    assert db.scalar(select(t.request.c.status)) == "running"


def test_unlisted_action_is_refused_at_execution(engine, db, approved_cycle_case):
    from aegisflow.manager.carry_out import carry_out
    from aegisflow.manager.decide import Accepted
    from tests.orchestration.conftest import REGISTRY

    item = approved_cycle_case
    with engine.begin() as conn:
        case = conn.execute(select(t.manager_case)).one()
        current = conn.execute(select(t.request)).one()
        carry_out(conn, case, Accepted.model_construct(action="approve"), current, item.clock[0], REGISTRY)
    assert db.scalar(select(t.manager_question.c.code)) == "action_not_allowed"
    assert db.scalar(select(t.retry_grant.c.id)) is None


def test_answer_task_window_counts_new_cases_at_same_clock(
    engine, db, approved_owner_question, client, signed_in
):
    from uuid import uuid4

    from aegisflow.contracts.entities import ErrorKind
    from aegisflow.db.engine import etag_of
    from aegisflow.manager.cases import open_case
    from tests.orchestration.conftest import REGISTRY

    item, q = approved_owner_question
    with engine.begin() as conn:
        conn.execute(
            insert(t.safe_setting).values(
                key="manager_fix",
                value={"perTask": 1},
                revision=1,
                changed_by="test",
            )
        )
    result = client.post(
        f"/api/v1/projects/{item.case.p}/requests/{item.case.r}/manager/answer",
        json={"questionId": q.id, "revision": q.revision, "optionId": "option-1", "text": None},
        headers=signed_in | {"If-Match": etag_of(q.id, q.revision), "Idempotency-Key": "window-answer"},
    )
    assert result.status_code == 200
    with engine.begin() as conn:
        answered = conn.execute(select(t.manager_question)).one()
        current = conn.execute(select(t.request)).one()
        run = conn.execute(select(t.stage_run).where(t.stage_run.c.id == answered.feedback_run_id)).one()
        for generation in (1, 2):
            attempt = uuid4().hex
            conn.execute(
                insert(t.attempt).values(
                    project_id=item.case.p,
                    request_id=item.case.r,
                    id=attempt,
                    stage_run_id=run.id,
                    generation=generation,
                    policy_epoch=current.policy_epoch,
                    ended_at=answered.answered_at,
                )
            )
            lease = item.case.lease.model_copy(update={"attempt_id": attempt, "generation": generation})
            assert open_case(
                conn,
                lease,
                current,
                run,
                ErrorKind.NO_CHANGE,
                "retry_limit",
                "failed",
                answered.answered_at,
                registry=REGISTRY,
            )
            case = conn.execute(select(t.manager_case).where(t.manager_case.c.attempt_id == attempt)).one()
            if generation == 1:
                assert case.state == "queued"
                conn.execute(
                    update(t.manager_case)
                    .where(t.manager_case.c.id == case.id)
                    .values(
                        state="decided",
                        ended_at=answered.answered_at,
                        action=item.ticket.action,
                        ticket=item.ticket.model_dump(mode="json"),
                    )
                )
            else:
                assert case.stop_reason == "per_task"
                assert case.ended_at >= case.created_at


def test_cancel_option_needs_no_reconciliation_or_retry_grant(engine, db, owner_question, client, signed_in):
    from aegisflow.db.engine import etag_of
    from aegisflow.manager.question import _FIXED

    item, q, _ = owner_question
    with engine.begin() as conn:
        conn.execute(update(t.manager_question).values(payload=q.payload | {"options": list(_FIXED)}))
        conn.execute(update(t.attempt).values(pending_tokens=1))
    response = client.post(
        f"/api/v1/projects/{item.case.p}/requests/{item.case.r}/manager/answer",
        json={"questionId": q.id, "revision": q.revision, "optionId": "cancel", "text": None},
        headers=signed_in | {"If-Match": etag_of(q.id, q.revision), "Idempotency-Key": "cancel-option"},
    )
    assert response.status_code == 200, response.json()
    assert db.scalar(select(t.request.c.status)) == "cancelled"
    assert db.scalar(select(t.retry_grant.c.id)) is None
    assert db.scalar(select(t.attempt.c.pending_tokens)) == 1
    assert db.scalar(select(t.manager_question.c.answered_at)) is not None


@pytest.mark.parametrize("sent", [False, True])
def test_busy_account_queues_then_resumes_without_owner(engine, db, cycle_case, sent):
    from datetime import timedelta

    from aegisflow.ask_manager import provider

    item = cycle_case
    pick = item.cycle.pick
    if sent:
        item.cycle.call = lambda *args, **kwargs: provider.NotSent(code="busy")
    else:
        item.cycle.pick = lambda conn, **kwargs: provider.Unavailable(code="busy")
    assert item.cycle.run()
    assert db.scalar(select(t.manager_case.c.state)) == "queued"
    assert db.scalar(select(t.manager_question.c.id)) is None
    assert not item.calls
    assert not db.scalar(select(t.manager_call.c.id).where(t.manager_call.c.state != "not_sent"))
    assert not db.scalar(select(t.reservation.c.id).where(t.reservation.c.status == "held"))
    db.rollback()
    item.cycle.worker_id = "worker-two"
    item.cycle.pick = pick
    item.cycle.call = item.answer
    assert not item.cycle.run()
    item.clock[0] += timedelta(seconds=14)
    assert not item.cycle.run()
    item.clock[0] += timedelta(seconds=1)
    assert item.cycle.run()
    assert len(item.calls) == 1
    assert db.scalar(select(t.manager_case.c.state)) == "decided"


def test_busy_case_waits_fifteen_seconds_before_next_claim(engine, db, cycle_case):
    from datetime import timedelta

    from aegisflow.ask_manager import provider

    item = cycle_case
    item.cycle.pick = lambda conn, **kwargs: provider.Unavailable(code="busy")
    assert item.cycle.run()
    item.clock[0] += timedelta(seconds=14)
    assert item.cycle._claim() is None
    item.clock[0] += timedelta(seconds=1)
    assert item.cycle._claim() is not None


def test_busy_account_asks_only_after_fifteen_minutes(engine, db, cycle_case):
    from datetime import timedelta

    from aegisflow.ask_manager import provider

    item = cycle_case
    item.cycle.pick = lambda conn, **kwargs: provider.Unavailable(code="busy")
    assert item.cycle.run()
    item.clock[0] += timedelta(minutes=14, seconds=59)
    assert item.cycle.run()
    assert db.scalar(select(t.manager_question.c.id)) is None
    db.rollback()
    item.clock[0] += timedelta(seconds=1)
    assert item.cycle.run()
    assert db.scalar(select(t.manager_question.c.code)) == "busy"
    assert not item.calls


def test_replan_answer_stops_at_fresh_plan_approval(engine, db, approved_owner_question, client, signed_in):
    from aegisflow.db.engine import etag_of
    from aegisflow.execution.fake_adapter import FakeAdapter
    from tests.orchestration.conftest import REGISTRY, run_jobs

    item, q = approved_owner_question
    previous = db.scalar(select(t.plan.c.version))
    db.rollback()
    response = client.post(
        f"/api/v1/projects/{item.case.p}/requests/{item.case.r}/manager/answer",
        json={"questionId": q.id, "revision": q.revision, "optionId": "option-2", "text": None},
        headers=signed_in | {"If-Match": etag_of(q.id, q.revision), "Idempotency-Key": "replan-answer"},
    )
    assert response.status_code == 200, response.json()
    assert not db.scalar(select(t.approval.c.id).where(t.approval.c.active))
    db.rollback()
    assert run_jobs(engine, item.case.store, FakeAdapter(REGISTRY))
    latest = db.execute(select(t.plan).order_by(t.plan.c.version.desc()).limit(1)).one()
    assert latest.version == previous + 1
    assert db.scalar(select(t.request.c.status)) == "waiting_approval"
    gate = db.execute(select(t.gate).where(t.gate.c.kind == "plan", t.gate.c.closed_at.is_(None))).one()
    assert gate.digest == latest.digest
    assert not db.scalar(select(t.approval.c.id).where(t.approval.c.active))


@pytest.mark.parametrize("approved_owner_question", ["request-check"], indirect=True)
def test_answer_renews_tries_for_the_actual_repair_task(
    engine, db, approved_owner_question, client, signed_in
):
    from aegisflow.db.engine import etag_of
    from aegisflow.manager.question import task_window

    item, q = approved_owner_question
    assert q.task_id is None
    response = client.post(
        f"/api/v1/projects/{item.case.p}/requests/{item.case.r}/manager/answer",
        json={"questionId": q.id, "revision": q.revision, "optionId": "option-1", "text": None},
        headers=signed_in | {"If-Match": etag_of(q.id, q.revision), "Idempotency-Key": "repair-answer"},
    )
    assert response.status_code == 200, response.json()
    answered = db.execute(select(t.manager_question)).one()
    run = db.execute(select(t.stage_run).where(t.stage_run.c.id == answered.feedback_run_id)).one()
    assert run.task_id is not None
    assert answered.task_id == run.task_id
    assert task_window(db, item.case.p, item.case.r, run.task_id) == answered.answered_at


def test_question_history_uses_earlier_case_codes(engine, db, action_seed):
    from aegisflow.contracts.entities import ErrorKind
    from aegisflow.execution.adapter import StageResult
    from aegisflow.manager.ticket import Ticket
    from tests.manager.test_ticket import payload
    from tests.orchestration.conftest import run_jobs

    item = action_seed()
    item.cycle._finish(item.cycle._claim(), ticket=item.ticket)

    class Fails:
        def run(self, data, output, stop):
            return StageResult(error_kind=ErrorKind.NO_CHANGE)

    assert run_jobs(engine, item.case.store, Fails())
    item.cycle._finish(item.cycle._claim(), ticket=Ticket.model_validate(payload("ask_owner")))
    question = db.execute(select(t.manager_question)).one()
    assert question.payload["tried"] == ["retry_with_guidance"]
    assert item.ticket.guidance not in str(question.payload)


def test_side_task_revision_does_not_spoil_answer(engine, db, approved_owner_question, client, signed_in):
    from aegisflow.db.engine import etag_of

    item, q = approved_owner_question
    with engine.begin() as conn:
        conn.execute(update(t.request).values(revision=t.request.c.revision + 1))
    response = client.post(
        f"/api/v1/projects/{item.case.p}/requests/{item.case.r}/manager/answer",
        json={"questionId": q.id, "revision": q.revision, "optionId": "option-1", "text": None},
        headers=signed_in | {"If-Match": etag_of(q.id, q.revision), "Idempotency-Key": "side-answer"},
    )
    assert response.status_code == 200, response.json()


@pytest.mark.parametrize("condition", ["plan_version", "approval_digest", "pending_tokens"])
def test_answer_refuses_outdated_approval_or_unsettled_attempt(
    engine, db, approved_owner_question, client, signed_in, condition
):
    from aegisflow.db.engine import etag_of

    item, q = approved_owner_question
    with engine.begin() as conn:
        if condition == "plan_version":
            conn.execute(update(t.stage_run).where(t.stage_run.c.id == item.case.run).values(plan_version=2))
        elif condition == "approval_digest":
            conn.execute(update(t.approval).values(digest="a" * 64))
        else:
            conn.execute(
                update(t.attempt).where(t.attempt.c.id == item.case.lease.attempt_id).values(pending_tokens=1)
            )
    response = client.post(
        f"/api/v1/projects/{item.case.p}/requests/{item.case.r}/manager/answer",
        json={"questionId": q.id, "revision": q.revision, "optionId": "option-1", "text": None},
        headers=signed_in | {"If-Match": etag_of(q.id, q.revision), "Idempotency-Key": "guard-answer"},
    )
    assert response.status_code == 422
    assert (
        "reconciliation_required" if condition == "pending_tokens" else "approval_required"
    ) in response.text
    assert db.scalar(select(t.manager_question.c.answered_at)) is None


def test_closed_question_stays_stale_when_newer_question_is_open(
    engine, db, approved_owner_question, client, signed_in
):
    from uuid import uuid4

    from aegisflow.db.engine import etag_of
    from aegisflow.manager.question import open_question

    item, q = approved_owner_question
    with engine.begin() as conn:
        old_case = conn.execute(select(t.manager_case).where(t.manager_case.c.id == q.case_id)).one()
        source = conn.execute(select(t.attempt).where(t.attempt.c.id != old_case.attempt_id)).first()
        assert source is not None
        source_run = conn.execute(select(t.stage_run).where(t.stage_run.c.id == source.stage_run_id)).one()
        case_id = uuid4().hex
        values = dict(old_case._mapping) | {
            "id": case_id,
            "stage_run_id": source_run.id,
            "attempt_id": source.id,
            "stage_id": source_run.stage_id,
        }
        conn.execute(insert(t.manager_case).values(**values))
        conn.execute(
            update(t.manager_question)
            .where(t.manager_question.c.id == q.id)
            .values(closed_at=item.case.at, closed_reason="superseded", revision=q.revision + 1)
        )
        case = conn.execute(select(t.manager_case).where(t.manager_case.c.id == case_id)).one()
        request = conn.execute(select(t.request)).one()
        open_question(conn, case, request, item.case.at, code="busy")
    response = client.post(
        f"/api/v1/projects/{item.case.p}/requests/{item.case.r}/manager/answer",
        json={"questionId": q.id, "revision": q.revision + 1, "optionId": "option-1", "text": None},
        headers=signed_in | {"If-Match": etag_of(q.id, q.revision + 1), "Idempotency-Key": "old-question"},
    )
    assert response.status_code == 412
    open_id = db.scalar(select(t.manager_question.c.id).where(t.manager_question.c.closed_at.is_(None)))
    assert open_id is not None and open_id != q.id


@pytest.mark.parametrize("changed", ["case", "run", "plan", "status", "reason"])
def test_question_binding_rejects_changed_work(
    engine, db, approved_owner_question, client, signed_in, changed
):
    from aegisflow.db.engine import etag_of

    item, q = approved_owner_question
    with engine.begin() as conn:
        if changed == "case":
            conn.execute(update(t.manager_case).values(revision=t.manager_case.c.revision + 1))
        elif changed == "run":
            conn.execute(
                update(t.stage_run)
                .where(t.stage_run.c.id == item.case.run)
                .values(revision=t.stage_run.c.revision + 1)
            )
        elif changed == "plan":
            conn.execute(update(t.plan).values(version=2))
        elif changed == "status":
            conn.execute(update(t.request).values(status="cancelled"))
        else:
            conn.execute(update(t.request).values(blocked_reason="budget"))
    response = client.post(
        f"/api/v1/projects/{item.case.p}/requests/{item.case.r}/manager/answer",
        json={"questionId": q.id, "revision": q.revision, "optionId": "option-1", "text": None},
        headers=signed_in | {"If-Match": etag_of(q.id, q.revision), "Idempotency-Key": "changed-work"},
    )
    assert response.status_code == 412
    assert response.json()["code"] == "stale_revision"
    assert db.scalar(select(t.manager_question.c.answered_at)) is None


def test_pause_closes_question_and_restores_original_block(engine, db, owner_question, client, signed_in):
    from aegisflow.db.engine import etag_of

    item, q, _ = owner_question
    original = db.scalar(select(t.manager_case.c.blocked_reason))
    current = db.execute(select(t.request)).one()
    db.rollback()
    root = f"/api/v1/projects/{item.case.p}/requests/{item.case.r}"
    for action in ("pause", "resume"):
        result = client.post(
            f"{root}/{action}",
            json={"revision": current.revision},
            headers=signed_in
            | {"If-Match": etag_of(current.id, current.revision), "Idempotency-Key": action},
        )
        assert result.status_code == 200, result.json()
        current = db.execute(select(t.request)).one()
        assert current.blocked_reason == original
        assert current.status == ("paused" if action == "pause" else "blocked")
        assert db.scalar(select(t.manager_question.c.closed_at)) is not None
        assert client.get(f"{root}/manager").json()["question"] is None
        db.rollback()
