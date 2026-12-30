from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, text, update

from aegisflow.api.blobs import BlobStore
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.execution.fake_adapter import FakeAdapter
from aegisflow.orchestration import execute, recovery, schedule
from aegisflow.orchestration.policy import EnginePolicy
from tests.api.test_fake_planning import create_and_drain
from tests.orchestration.conftest import REGISTRY, run_jobs

POLICY = EnginePolicy()
WORKFLOW = REGISTRY.workflows["small-change"]
TARGETS = (
    WORKFLOW.planning[-2],
    next(
        stage
        for stage in WORKFLOW.final.stages
        if any(output.name == "review" for output in REGISTRY.stages[stage].outputs)
    ),
)


class Crash(BaseException):
    pass


def request_row(engine, request_id):
    with engine.connect() as conn:
        return conn.execute(select(t.request).where(t.request.c.id == request_id)).one()


def command(client, headers, engine, project, request_id, action):
    row = request_row(engine, request_id)
    response = client.post(
        f"/api/v1/projects/{project}/requests/{request_id}/{action}",
        json={"revision": row.revision},
        headers=headers
        | {"Idempotency-Key": f"fault-{action}", "If-Match": etag_of(request_id, row.revision)},
    )
    assert response.status_code == 200, response.text


def approve(client, headers, engine, project):
    with engine.connect() as conn:
        gate = conn.execute(
            select(t.gate).where(t.gate.c.project_id == project, t.gate.c.kind == "plan")
        ).one()
    response = client.post(
        f"/api/v1/projects/{project}/requests/{gate.request_id}/approvals",
        json={
            "gateRunId": gate.gate_run_id,
            "gate": "plan",
            "revision": gate.revision,
            "digest": gate.digest,
            "decision": "approve",
        },
        headers=headers
        | {"Idempotency-Key": "fault-approve", "If-Match": etag_of(gate.gate_run_id, gate.revision)},
    )
    assert response.status_code == 200, response.text


def expire_and_recover(engine, attempt_id):
    with engine.begin() as conn:
        conn.execute(
            update(t.attempt)
            .where(t.attempt.c.id == attempt_id)
            .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=30))
        )
        expired = next(item for item in recovery.scan_expired(conn) if item.attempt_id == attempt_id)
    decision = recovery.recover(
        engine,
        expired,
        lambda _: recovery.Observations(process="stopped", external="clear"),
        registry=REGISTRY,
        policy=POLICY,
        now=datetime.now(UTC) - timedelta(seconds=10),
    )
    assert decision.action == "requeued"


@pytest.fixture
def scenario(client, signed_in, member_project, bind_repository, engine, tmp_path):
    project = member_project("simulation-fault")
    bind_repository(project)
    store = BlobStore(tmp_path)
    request = create_and_drain(client, signed_in, engine, store, project, drain=False)
    return project, request.id, store


def finish(client, signed_in, engine, scenario, adapter=None):
    project, request_id, store = scenario
    run_jobs(engine, store, adapter)
    if request_row(engine, request_id).status == "waiting_approval":
        approve(client, signed_in, engine, project)
        run_jobs(engine, store, adapter)
    assert request_row(engine, request_id).status == "pr_open"


def prepare_target(client, signed_in, engine, scenario, target):
    if target == TARGETS[1]:
        run_jobs(engine, scenario[2])
        approve(client, signed_in, engine, scenario[0])


def assert_single_accepts(engine, request_id):
    with engine.connect() as conn:
        runs = conn.execute(
            select(t.stage_run).where(
                t.stage_run.c.request_id == request_id, t.stage_run.c.status == "succeeded"
            )
        ).all()
        assert runs
        for run in runs:
            if REGISTRY.stages[run.stage_id].kind == "gate":
                continue
            attempts = conn.execute(select(t.attempt).where(t.attempt.c.stage_run_id == run.id)).all()
            assert sum(a.ended_at is not None and a.error_kind is None for a in attempts) == 1


@pytest.mark.parametrize("target", TARGETS)
def test_crash_before_commit_recovers(client, signed_in, engine, scenario, monkeypatch, target):
    prepare_target(client, signed_in, engine, scenario, target)
    original = execute.accept
    crashed = []

    def interrupt(conn, lease, *args, **kwargs):
        result = original(conn, lease, *args, **kwargs)
        stage = conn.scalar(select(t.stage_run.c.stage_id).where(t.stage_run.c.id == lease.run_id))
        if stage == target and not crashed:
            crashed.append((lease.run_id, lease.attempt_id))
            raise Crash()
        return result

    monkeypatch.setattr(execute, "accept", interrupt)
    with pytest.raises(Crash):
        run_jobs(engine, scenario[2])
    run_id, attempt_id = crashed[0]
    with engine.connect() as conn:
        assert (
            conn.scalar(
                select(func.count()).select_from(t.artifact).where(t.artifact.c.attempt_id == attempt_id)
            )
            == 0
        )
        assert conn.scalar(select(t.attempt.c.error_kind).where(t.attempt.c.id == attempt_id)) is None
        run = conn.execute(select(t.stage_run).where(t.stage_run.c.id == run_id)).one()
        assert run.status == "running"
        assert (
            conn.scalar(
                select(func.count())
                .select_from(t.stage_run)
                .where(t.stage_run.c.request_id == scenario[1], t.stage_run.c.step_index > run.step_index)
            )
            == 0
        )
    expire_and_recover(engine, attempt_id)
    finish(client, signed_in, engine, scenario)
    assert_single_accepts(engine, scenario[1])
    with engine.connect() as conn:
        assert (
            conn.scalar(
                select(func.count())
                .select_from(t.retry_grant)
                .where(t.retry_grant.c.request_id == scenario[1])
            )
            == 1
        )


@pytest.mark.parametrize("target", TARGETS)
def test_redelivery_after_commit_does_not_repeat(client, signed_in, engine, scenario, monkeypatch, target):
    prepare_target(client, signed_in, engine, scenario, target)
    original = execute.run_stage
    observed = []

    def deliver(engine_, store, adapter, registry, policy, project, run_id, worker):
        result = original(engine_, store, adapter, registry, policy, project, run_id, worker)
        with engine_.connect() as conn:
            stage = conn.scalar(select(t.stage_run.c.stage_id).where(t.stage_run.c.id == run_id))
        if stage == target and result == "accepted":
            with engine_.connect() as conn:
                job = conn.scalar(
                    text(
                        "SELECT count(*) FROM procrastinate_jobs "
                        "WHERE status = 'todo' AND args->>'run_id' = :run"
                    ),
                    {"run": run_id},
                )
                before = conn.scalar(
                    select(func.count())
                    .select_from(t.stage_run)
                    .where(t.stage_run.c.request_id == scenario[1])
                )
            assert job == 1
            assert original(engine_, store, adapter, registry, policy, project, run_id, worker) == "done"
            with engine_.connect() as conn:
                assert (
                    conn.scalar(
                        select(func.count())
                        .select_from(t.stage_run)
                        .where(t.stage_run.c.request_id == scenario[1])
                    )
                    == before
                )
                assert (
                    conn.scalar(
                        select(func.count()).select_from(t.attempt).where(t.attempt.c.stage_run_id == run_id)
                    )
                    == 1
                )
            observed.append(run_id)
        return result

    monkeypatch.setattr(execute, "run_stage", deliver)
    finish(client, signed_in, engine, scenario)
    assert len(observed) == 1


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("action", ["cancel", "pause"])
def test_command_during_adapter(client, signed_in, engine, scenario, target, action):
    prepare_target(client, signed_in, engine, scenario, target)

    class CommandAdapter(FakeAdapter):
        attempt_id = None

        def run(self, stage_input, output_dir, stop):
            if stage_input.stage_id == target and self.attempt_id is None:
                self.attempt_id = stage_input.attempt_id
                command(client, signed_in, engine, scenario[0], scenario[1], action)
            return super().run(stage_input, output_dir, stop)

    adapter = CommandAdapter(REGISTRY)
    run_jobs(engine, scenario[2], adapter)
    assert adapter.attempt_id is not None
    with engine.connect() as conn:
        count = conn.scalar(
            select(func.count()).select_from(t.artifact).where(t.artifact.c.attempt_id == adapter.attempt_id)
        )
    if action == "cancel":
        assert count == 0
        assert request_row(engine, scenario[1]).status == "cancelled"
        assert not any(x == "accepted" for x in run_jobs(engine, scenario[2], adapter))
    else:
        assert count > 0
        assert request_row(engine, scenario[1]).status == "paused"
        command(client, signed_in, engine, scenario[0], scenario[1], "resume")
        finish(client, signed_in, engine, scenario, adapter)
        assert adapter.calls[(target, None)] == 1


def test_missing_acceptance_blocks_before_implement(client, signed_in, engine, scenario, monkeypatch):
    run_jobs(engine, scenario[2])
    approve(client, signed_in, engine, scenario[0])
    original = schedule.available_inputs
    monkeypatch.setattr(
        schedule, "available_inputs", lambda *args, **kwargs: original(*args, **kwargs) - {"acceptance"}
    )
    run_jobs(engine, scenario[2])
    row = request_row(engine, scenario[1])
    assert row.status == "blocked" and row.blocked_reason == "input_missing"
    with engine.connect() as conn:
        assert (
            conn.scalar(
                select(func.count())
                .select_from(t.attempt.join(t.stage_run))
                .where(t.stage_run.c.request_id == scenario[1], t.stage_run.c.stage_id == "implement")
            )
            == 0
        )


@pytest.mark.parametrize("target", TARGETS)
def test_recovery_during_adapter_rejects_old_generation(client, signed_in, engine, scenario, target):
    prepare_target(client, signed_in, engine, scenario, target)

    class LostLease(FakeAdapter):
        attempt_id = None

        def run(self, stage_input, output_dir, stop):
            if stage_input.stage_id == target and self.attempt_id is None:
                self.attempt_id = stage_input.attempt_id
                expire_and_recover(engine, stage_input.attempt_id)
            return super().run(stage_input, output_dir, stop)

    adapter = LostLease(REGISTRY)
    finish(client, signed_in, engine, scenario, adapter)
    assert adapter.attempt_id is not None
    with engine.connect() as conn:
        assert (
            conn.scalar(
                select(func.count())
                .select_from(t.artifact)
                .where(t.artifact.c.attempt_id == adapter.attempt_id)
            )
            == 0
        )
        old = conn.execute(select(t.attempt).where(t.attempt.c.id == adapter.attempt_id)).one()
        attempts = conn.execute(
            select(t.attempt)
            .where(t.attempt.c.stage_run_id == old.stage_run_id)
            .order_by(t.attempt.c.generation)
        ).all()
        assert len(attempts) == 2 and attempts[1].generation > old.generation
        assert attempts[1].error_kind is None and attempts[1].ended_at is not None


def test_crash_inside_fail_attempt_with_review_report(client, signed_in, engine, scenario, monkeypatch):
    prepare_target(client, signed_in, engine, scenario, TARGETS[1])
    original = execute.fail_attempt
    crashed = []

    def interrupt(conn, lease, *args, **kwargs):
        result = original(conn, lease, *args, **kwargs)
        if kwargs.get("reports") and not crashed:
            crashed.append(lease.attempt_id)
            raise Crash()
        return result

    monkeypatch.setattr(execute, "fail_attempt", interrupt)
    adapter = FakeAdapter(REGISTRY, script={(TARGETS[1], None, 1): "report"})
    with pytest.raises(Crash):
        run_jobs(engine, scenario[2], adapter)
    attempt_id = crashed[0]
    with engine.connect() as conn:
        assert (
            conn.scalar(
                select(func.count()).select_from(t.artifact).where(t.artifact.c.attempt_id == attempt_id)
            )
            == 0
        )
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.id == attempt_id)).one()
        assert attempt.ended_at is None and attempt.error_kind is None
    expire_and_recover(engine, attempt_id)
    finish(client, signed_in, engine, scenario, adapter)
    assert adapter.calls[(TARGETS[1], None)] == 2
