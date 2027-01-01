"""Chỉ chạy tuần tự task độc lập khi chưa có mã hỏng được nhận."""

from uuid import uuid4

import pytest
from sqlalchemy import insert, select, update

from aegisflow.db import tables as t

pytest_plugins = ("tests.orchestration.test_manager_questions",)


@pytest.fixture
def independent_question(engine, db, action_seed, owner, clock, request):
    from aegisflow.api.decisions import request_steps
    from aegisflow.contracts.artifacts import Plan
    from aegisflow.contracts.base import canonical_json, digest_of
    from aegisflow.manager.ticket import Ticket
    from tests.manager.test_ticket import payload
    from tests.orchestration.conftest import REGISTRY

    item = action_seed()
    clock.now = item.case.at
    with engine.begin() as conn:
        conn.execute(insert(t.project_member).values(project_id=item.case.p, actor_id=owner))
        plan = conn.execute(select(t.plan)).one()
        first = plan.payload["tasks"][0]
        tasks = [
            first,
            first | {"key": "TASK-002", "depends_on": [], "design_refs": [], "allowed_files": ["README.md"]},
            first
            | {
                "key": "TASK-003",
                "depends_on": [first["key"]],
                "design_refs": [],
                "allowed_files": ["README.md"],
            },
        ]
        draft = Plan.model_validate(plan.payload | {"tasks": tasks})
        digest = digest_of(draft, {"digest"})
        value = draft.model_copy(update={"digest": digest}).model_dump(mode="json")
        blob = item.case.store.write(canonical_json(value))
        conn.execute(update(t.plan).values(payload=value, digest=digest))
        conn.execute(
            update(t.artifact)
            .where(t.artifact.c.id == plan.artifact_id)
            .values(content=value, sha256=blob, blob_sha256=blob, size_bytes=len(canonical_json(value)))
        )
        conn.execute(update(t.approval).values(digest=digest))
        conn.execute(update(t.gate).values(digest=digest))
        for task in tasks[1:]:
            conn.execute(
                insert(t.task).values(
                    project_id=item.case.p,
                    request_id=item.case.r,
                    id=uuid4().hex,
                    key=task["key"],
                    title=task["title"],
                    status="planned",
                    revision=1,
                    token_estimate=10,
                )
            )
        current = conn.execute(select(t.request)).one()
        steps = request_steps(conn, REGISTRY, current)
        # Fixture cũ có sẵn output, bỏ chúng khỏi task thất bại như lỗi trước khi nộp mã.
        conn.execute(t.artifact.delete().where(t.artifact.c.task_id == item.case.task))
        if getattr(request, "param", None) == "partial":
            failed = conn.execute(select(t.stage_run).where(t.stage_run.c.id == item.case.run)).one()
            conn.execute(update(t.stage_run).where(t.stage_run.c.id == failed.id).values(run_no=2))
            conn.execute(
                insert(t.stage_run).values(
                    project_id=item.case.p,
                    request_id=item.case.r,
                    id=uuid4().hex,
                    task_id=failed.task_id,
                    stage_id=failed.stage_id,
                    scope="task",
                    step_index=failed.step_index,
                    plan_version=failed.plan_version,
                    run_no=1,
                    status="succeeded",
                    revision=1,
                )
            )
    item.cycle._finish(item.cycle._claim(), ticket=Ticket.model_validate(payload("ask_owner")))
    return item, steps


def test_independent_task_runs_serially_and_answer_survives_completion(
    engine, db, independent_question, client, signed_in
):
    from aegisflow.db.engine import etag_of
    from aegisflow.execution.fake_adapter import FakeAdapter
    from tests.orchestration.conftest import REGISTRY, run_jobs

    item, steps = independent_question
    q = db.execute(select(t.manager_question)).one()
    cursor = db.scalar(select(t.request.c.cursor))
    queued = db.execute(select(t.stage_run).where(t.stage_run.c.status == "queued")).all()
    assert len(queued) == 1
    side = db.execute(select(t.task).where(t.task.c.key == "TASK-002")).one()
    assert queued[0].task_id == side.id
    db.rollback()
    captured = []
    fake = FakeAdapter(REGISTRY)

    class Capture:
        def run(self, data, output, stop):
            captured.append(data)
            body = client.get(f"/api/v1/projects/{item.case.p}/requests/{item.case.r}/manager").json()
            assert body["question"]["stillRunning"] == ["TASK-002"]
            return fake.run(data, output, stop)

    outcomes = run_jobs(engine, item.case.store, Capture())
    assert outcomes
    assert captured and all(d.task_key == "TASK-002" for d in captured), (
        outcomes,
        db.execute(select(t.stage_run.c.stage_id, t.stage_run.c.status, t.stage_run.c.reason)).all(),
        list(db.scalars(select(t.attempt.c.error_kind))),
    )
    assert db.scalar(select(t.request.c.status)) == "blocked"
    assert db.scalar(select(t.request.c.cursor)) == cursor
    assert db.scalar(select(t.task.c.status).where(t.task.c.key == "TASK-002")) == "completed"
    assert db.scalar(select(t.task.c.status).where(t.task.c.key == "TASK-003")) == "planned"
    response = client.post(
        f"/api/v1/projects/{item.case.p}/requests/{item.case.r}/manager/answer",
        json={"questionId": q.id, "revision": q.revision, "optionId": "option-1", "text": None},
        headers=signed_in | {"If-Match": etag_of(q.id, q.revision), "Idempotency-Key": "side-completed"},
    )
    assert response.status_code == 200, response.json()


@pytest.mark.parametrize("independent_question", ["partial"], indirect=True)
def test_partial_failed_code_blocks_independent_checks(engine, db, independent_question):
    from aegisflow.orchestration.schedule import schedule_next
    from tests.orchestration.conftest import REGISTRY

    item, _ = independent_question
    with engine.begin() as conn:
        current = conn.execute(select(t.request)).one()
        assert schedule_next(conn, current, registry=REGISTRY, now=item.case.at) == ()
    assert db.scalar(select(t.task.c.status).where(t.task.c.key == "TASK-002")) == "planned"
    assert db.scalar(select(t.stage_run.c.id).where(t.stage_run.c.status == "queued")) is None


@pytest.mark.parametrize("guard", ["error_kind", "busy", "runtime", "approval"])
def test_independent_schedule_refuses_unsafe_state(engine, db, independent_question, guard):
    from aegisflow.manager.independent import schedule
    from tests.orchestration.conftest import REGISTRY

    item, _ = independent_question
    with engine.begin() as conn:
        conn.execute(
            update(t.stage_run)
            .where(t.stage_run.c.reason == "manager_independent")
            .values(status="cancelled", reason="superseded")
        )
        conn.execute(update(t.task).where(t.task.c.key == "TASK-002").values(status="planned"))
        if guard == "error_kind":
            conn.execute(update(t.manager_case).values(error_kind="test_fail"))
        elif guard == "busy":
            conn.execute(
                update(t.stage_run).where(t.stage_run.c.id == item.case.run).values(status="running")
            )
        elif guard == "approval":
            conn.execute(update(t.approval).values(decision="rejected"))
        else:
            conn.execute(
                insert(t.runtime_profile).values(
                    id="guard-profile",
                    cli="codex",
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
                    profile_id="guard-profile",
                    container_name="guard-container",
                )
            )
        current = conn.execute(select(t.request)).one()
        assert schedule(conn, current, REGISTRY, item.case.at) == ()


def test_independent_run_cannot_target_question_task(engine, db, independent_question):
    from types import SimpleNamespace

    from aegisflow.manager.independent import allowed_run

    with engine.connect() as conn:
        current = conn.execute(select(t.request)).one()
        q = conn.execute(select(t.manager_question)).one()
        run = conn.execute(select(t.stage_run).where(t.stage_run.c.reason == "manager_independent")).one()
        assert allowed_run(conn, current, run)
        same_task = SimpleNamespace(**(dict(run._mapping) | {"task_id": q.task_id}))
        assert not allowed_run(conn, current, same_task)


def test_answer_waits_for_independent_writer(engine, db, independent_question, client, signed_in):
    from aegisflow.db.engine import etag_of
    from aegisflow.orchestration.claim import Lease, claim
    from aegisflow.orchestration.policy import EnginePolicy
    from tests.orchestration.conftest import REGISTRY

    item, _ = independent_question
    q = db.execute(select(t.manager_question)).one()
    run = db.execute(select(t.stage_run).where(t.stage_run.c.status == "queued")).one()
    db.rollback()
    with engine.begin() as conn:
        lease = claim(
            conn,
            item.case.p,
            run.id,
            "side-worker",
            policy=EnginePolicy(),
            registry=REGISTRY,
            now=item.case.at,
        )
        assert isinstance(lease, Lease)
    response = client.post(
        f"/api/v1/projects/{item.case.p}/requests/{item.case.r}/manager/answer",
        json={"questionId": q.id, "revision": q.revision, "optionId": "option-1", "text": None},
        headers=signed_in | {"If-Match": etag_of(q.id, q.revision), "Idempotency-Key": "busy-side"},
    )
    assert response.status_code == 422
    assert response.json()["reasons"] == ["reconciliation_required"]
    assert db.scalar(select(t.manager_question.c.closed_at)) is None
    assert db.scalar(select(t.attempt.c.holds_write).where(t.attempt.c.id == lease.attempt_id)) is True


def test_independent_ready_is_redelivered_after_worker_crash(engine, db, independent_question):
    from aegisflow.orchestration.relay import redeliver
    from tests.orchestration.conftest import REGISTRY

    item, _ = independent_question
    with engine.begin() as conn:
        conn.execute(t.outbox.delete().where(t.outbox.c.topic == "stage.ready"))
    assert redeliver(engine, REGISTRY) == 1


def test_answer_cancels_queued_side_work_before_retry(engine, db, independent_question, client, signed_in):
    from aegisflow.db.engine import etag_of

    item, _ = independent_question
    q = db.execute(select(t.manager_question)).one()
    side = db.execute(select(t.stage_run).where(t.stage_run.c.status == "queued")).one()
    response = client.post(
        f"/api/v1/projects/{item.case.p}/requests/{item.case.r}/manager/answer",
        json={"questionId": q.id, "revision": q.revision, "optionId": "option-1", "text": None},
        headers=signed_in | {"If-Match": etag_of(q.id, q.revision), "Idempotency-Key": "queued-side"},
    )
    assert response.status_code == 200, response.json()
    assert db.scalar(select(t.stage_run.c.status).where(t.stage_run.c.id == side.id)) == "cancelled"
    assert db.scalar(select(t.request.c.status)) == "running"


@pytest.mark.parametrize("changed", ["question", "epoch", "generation", "expiry", "plan"])
def test_independent_lease_keeps_all_fencing(engine, db, independent_question, changed):
    from datetime import timedelta

    from aegisflow.orchestration.claim import Lease, claim, fence
    from aegisflow.orchestration.policy import EnginePolicy
    from tests.orchestration.conftest import REGISTRY

    item, _ = independent_question
    run = db.execute(select(t.stage_run).where(t.stage_run.c.status == "queued")).one()
    db.rollback()
    with engine.begin() as conn:
        lease = claim(
            conn,
            item.case.p,
            run.id,
            "side-worker",
            policy=EnginePolicy(),
            registry=REGISTRY,
            now=item.case.at,
        )
        assert isinstance(lease, Lease)
        if changed == "question":
            from aegisflow.manager.question import close_questions

            close_questions(conn, item.case.p, item.case.r, "owner_pause", item.case.at)
        elif changed == "epoch":
            conn.execute(update(t.request).values(policy_epoch=t.request.c.policy_epoch + 1))
        elif changed == "generation":
            lease = lease.model_copy(update={"generation": lease.generation + 1})
        elif changed == "plan":
            conn.execute(update(t.plan).values(version=2))
        at = lease.expires_at if changed == "expiry" else item.case.at + timedelta(seconds=1)
        assert fence(conn, lease, now=at) is None


def test_independent_budget_stop_keeps_original_question(engine, db, independent_question):
    from aegisflow.orchestration.claim import NotClaimed, claim
    from aegisflow.orchestration.policy import EnginePolicy
    from aegisflow.usage.policy import BudgetPolicy
    from tests.orchestration.conftest import REGISTRY

    item, _ = independent_question
    q = db.execute(select(t.manager_question)).one()
    run = db.execute(select(t.stage_run).where(t.stage_run.c.status == "queued")).one()
    db.rollback()
    with engine.begin() as conn:
        result = claim(
            conn,
            item.case.p,
            run.id,
            "side-worker",
            policy=EnginePolicy(),
            budget=BudgetPolicy(project_day_tokens=1, global_day_tokens=1),
            registry=REGISTRY,
            now=item.case.at,
        )
        assert isinstance(result, NotClaimed) and result.reason == "budget"
    current = db.execute(select(t.request)).one()
    assert (current.status, current.blocked_reason) == ("blocked", "manager_question")
    limits = list(
        db.scalars(
            select(t.budget_fund.c.limit_tokens).where(
                t.budget_fund.c.scope.in_(("project_day", "global_day"))
            )
        )
    )
    assert limits == [1, 1]
    assert db.scalar(select(t.manager_question.c.closed_at).where(t.manager_question.c.id == q.id)) is None
    assert db.scalar(select(t.stage_run.c.status).where(t.stage_run.c.id == run.id)) == "cancelled"


def test_pause_closes_question_and_cancels_queued_side_work(
    engine, db, independent_question, client, signed_in
):
    from aegisflow.db.engine import etag_of

    item, _ = independent_question
    current = db.execute(select(t.request)).one()
    side = db.execute(select(t.stage_run).where(t.stage_run.c.reason == "manager_independent")).one()
    db.rollback()
    result = client.post(
        f"/api/v1/projects/{item.case.p}/requests/{item.case.r}/pause",
        json={"revision": current.revision},
        headers=signed_in
        | {"If-Match": etag_of(current.id, current.revision), "Idempotency-Key": "pause-side"},
    )
    assert result.status_code == 200, result.json()
    assert db.scalar(select(t.manager_question.c.closed_at)) is not None
    assert db.scalar(select(t.stage_run.c.status).where(t.stage_run.c.id == side.id)) == "cancelled"
