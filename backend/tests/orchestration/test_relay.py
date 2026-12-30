from sqlalchemy import text

from aegisflow.orchestration import relay
from aegisflow.orchestration.relay import defer_run
from tests.orchestration.conftest import REGISTRY


def test_real_github_waits_for_refresh_before_choosing_base(
    engine, make_project, make_request, bind_repository
):
    from datetime import UTC, datetime

    from sqlalchemy import select

    from aegisflow.db import tables as t

    project = make_project("fresh-planning-base")
    request_id = make_request(project)
    bind_repository(project, remote_sha="a" * 40)
    import pytest

    from aegisflow.execution.outbox import LeaveQueued

    with engine.begin() as conn, pytest.raises(LeaveQueued):
        relay.advance_request(conn, project, request_id, REGISTRY, datetime.now(UTC), follow_base=True)
    with engine.connect() as conn:
        assert conn.scalar(select(t.request.c.base_sha).where(t.request.c.id == request_id)) is None


def test_failed_refresh_is_finished_and_base_evidence_is_frozen(
    engine, make_project, make_request, bind_repository
):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import select, update

    from aegisflow.db import tables as t

    at = datetime.now(UTC)
    project = make_project("failed-refresh-base")
    request_id = make_request(project, created_at=at)
    repo = bind_repository(
        project,
        remote_sha="a" * 40,
        refreshed_at=at,
        remote_fetched_at=at - timedelta(days=1),
        refresh_error="network_failed",
    )
    with engine.begin() as conn:
        assert len(relay.advance_request(conn, project, request_id, REGISTRY, at, follow_base=True)) == 1
        row = conn.execute(select(t.request).where(t.request.c.id == request_id)).one()
        assert row.base_sha == "a" * 40
        assert row.base_fetched_at == at - timedelta(days=1)
        assert row.base_refresh_error == "network_failed"
        conn.execute(
            update(t.repository_binding)
            .where(t.repository_binding.c.id == repo)
            .values(remote_sha="b" * 40, refreshed_at=at - timedelta(minutes=2), refresh_error=None)
        )
        relay.advance_request(conn, project, request_id, REGISTRY, at, follow_base=True)
        again = conn.execute(select(t.request).where(t.request.c.id == request_id)).one()
        assert again.base_sha == row.base_sha
        assert again.base_fetched_at == row.base_fetched_at
        assert again.base_refresh_error == row.base_refresh_error


def test_real_github_rejects_stale_refresh_and_missing_commit(
    engine, make_project, make_request, bind_repository
):
    from datetime import UTC, datetime, timedelta

    import pytest
    from sqlalchemy import update

    from aegisflow.db import tables as t
    from aegisflow.execution.outbox import LeaveQueued

    at = datetime.now(UTC)
    project = make_project("stale-refresh")
    request_id = make_request(project, created_at=at)
    repo = bind_repository(project, remote_sha="a" * 40, refreshed_at=at - timedelta(seconds=61))
    with engine.begin() as conn:
        with pytest.raises(LeaveQueued):
            relay.advance_request(conn, project, request_id, REGISTRY, at, follow_base=True)
        conn.execute(
            update(t.repository_binding)
            .where(t.repository_binding.c.id == repo)
            .values(refreshed_at=at, remote_sha=None, refresh_error="network_failed")
        )
        with pytest.raises(LeaveQueued):
            relay.advance_request(conn, project, request_id, REGISTRY, at, follow_base=True)


def test_refresh_before_request_window_waits_and_simulated_path_is_unchanged(
    engine, make_project, make_request, bind_repository
):
    from datetime import UTC, datetime, timedelta

    import pytest
    from sqlalchemy import select

    from aegisflow.db import tables as t
    from aegisflow.execution.outbox import LeaveQueued

    at = datetime.now(UTC)
    project = make_project("creation-window")
    request_id = make_request(project, created_at=at + timedelta(seconds=120))
    bind_repository(project, remote_sha="a" * 40, refreshed_at=at)
    with engine.begin() as conn:
        with pytest.raises(LeaveQueued):
            relay.advance_request(conn, project, request_id, REGISTRY, at, follow_base=True)
        assert len(relay.advance_request(conn, project, request_id, REGISTRY, at)) == 1
        row = conn.execute(select(t.request).where(t.request.c.id == request_id)).one()
        assert row.base_sha == "a" * 40
        assert row.base_fetched_at is None and row.base_refresh_error is None


def test_defer_deduplicates_queueing_lock(engine, run_seed):
    project, _, run = run_seed()
    with engine.begin() as conn:
        assert defer_run(conn, project, run, 1) is True
        assert defer_run(conn, project, run, 1) is False
        jobs = conn.execute(
            text(
                "SELECT task_name, queue_name, args, lock FROM procrastinate_jobs WHERE queueing_lock = :key"
            ),
            {"key": f"run:{run}:1"},
        ).all()
        assert len(jobs) == 1
        assert jobs[0].task_name == "run_stage"
        assert jobs[0].queue_name == "stages"
        assert jobs[0].args == {"project_id": project, "run_id": run}
        assert jobs[0].lock is None


def test_job_is_added_when_fairness_fails_in_sql(engine, run_seed, monkeypatch, caplog):
    project, _, run = run_seed()
    monkeypatch.setattr(relay, "rebalance", lambda conn: conn.execute(text("SELECT 1/0")))
    with engine.begin() as conn:
        assert defer_run(conn, project, run, 1) is True
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM procrastinate_jobs WHERE status = 'todo'")) == 1
    assert "queue_fairness DataError" in caplog.text


def test_redeliver_queued_run_only_once(engine, run_seed):
    from sqlalchemy import text, update

    from aegisflow.db import tables as t
    from aegisflow.orchestration.relay import redeliver

    project, request, run = run_seed()
    with engine.begin() as conn:
        conn.execute(update(t.request).where(t.request.c.id == request).values(base_sha="a" * 40))
    assert redeliver(engine, REGISTRY) == 1
    assert redeliver(engine, REGISTRY) == 0
    with engine.connect() as conn:
        assert (
            conn.scalar(
                text("SELECT count(*) FROM procrastinate_jobs WHERE queueing_lock = :key"),
                {"key": f"run:{run}:1"},
            )
            == 1
        )


def test_handler_exception_rolls_back_job(engine, run_seed):
    from datetime import UTC, datetime

    from sqlalchemy import insert, select

    from aegisflow.db import tables as t
    from aegisflow.execution.outbox import drain

    project, request, run = run_seed()
    with engine.begin() as conn:
        conn.execute(
            insert(t.outbox).values(
                project_id=project,
                topic="stage.ready",
                dedupe_key=f"test:{run}",
                payload={"run_id": run, "request_id": request, "generation": 1},
            )
        )

    def crash(conn, item, at):
        assert defer_run(conn, project, run, 1)
        raise ValueError("failure")

    assert drain(engine, {"stage.ready": crash}, now=datetime.now(UTC)) == 0
    with engine.connect() as conn:
        assert (
            conn.scalar(
                text("SELECT count(*) FROM procrastinate_jobs WHERE queueing_lock = :key"),
                {"key": f"run:{run}:1"},
            )
            == 0
        )
        item = conn.execute(select(t.outbox).where(t.outbox.c.dedupe_key == f"test:{run}")).one()
        assert item.done_at is None
        assert item.tries == 1


def test_relay_planning_matches_k03(client, signed_in, member_project, bind_repository, engine, tmp_path):
    from sqlalchemy import select

    from aegisflow.api.blobs import BlobStore
    from aegisflow.db import tables as t
    from tests.api.test_fake_planning import create_and_drain
    from tests.orchestration.conftest import run_jobs

    project = member_project("new-planning")
    bind_repository(project)
    store = BlobStore(tmp_path)
    row = create_and_drain(client, signed_in, engine, store, project, drain=False)
    assert run_jobs(engine, store)
    with engine.connect() as conn:
        kinds = set(conn.scalars(select(t.artifact.c.kind).where(t.artifact.c.project_id == project)))
        tasks = conn.execute(
            select(t.task.c.key, t.task.c.status).where(t.task.c.project_id == project)
        ).all()
        gate = conn.execute(
            select(t.gate.c.kind, t.gate.c.closed_at).where(t.gate.c.project_id == project)
        ).one()
        payload = conn.scalar(select(t.plan.c.payload).where(t.plan.c.project_id == project))
        assert kinds == {"acceptance", "plan", "plan_md", "requirements", "context_pack"}
        assert tasks == [("TASK-001", "planned")]
        assert gate == ("plan", None)
        assert set(payload) == {
            "version",
            "digest",
            "base_sha",
            "workflow",
            "acceptance_digest",
            "config_digest",
            "baseline_digest",
            "tasks",
            "required_suites",
            "missing_skills",
            "suggested_type",
        }
        assert conn.scalar(select(t.request.c.status).where(t.request.c.id == row.id)) == "waiting_approval"


def test_relay_duplicate_and_noop_topics(engine, run_seed):
    from sqlalchemy import insert, select, update

    from aegisflow.db import tables as t
    from aegisflow.orchestration.relay import relay

    project, request, run = run_seed()
    with engine.begin() as conn:
        for i, topic in enumerate(("stage.ready", "stage.ready", "request.paused", "request.cancelled")):
            conn.execute(
                insert(t.outbox).values(
                    project_id=project,
                    topic=topic,
                    dedupe_key=f"relay:{run}:{i}",
                    payload={"request_id": request, "run_id": run, "generation": 1},
                )
            )
    assert relay(engine, REGISTRY) == 4
    with engine.begin() as conn:
        assert conn.scalar(text("SELECT count(*) FROM procrastinate_jobs")) == 1
        assert len(conn.execute(select(t.outbox).where(t.outbox.c.done_at.is_not(None))).all()) == 4
        conn.execute(update(t.stage_run).where(t.stage_run.c.id == run).values(status="succeeded"))
        conn.execute(
            insert(t.outbox).values(
                project_id=project,
                topic="stage.ready",
                dedupe_key=f"late:{run}",
                payload={"request_id": request, "run_id": run, "generation": 2},
            )
        )
    assert relay(engine, REGISTRY) == 1
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM procrastinate_jobs")) == 1


def test_missing_binding_fails_after_three_tries(engine, make_project, make_request):
    from sqlalchemy import insert, select

    from aegisflow.db import tables as t
    from aegisflow.orchestration.relay import relay

    project = make_project("missing-binding")
    request = make_request(project, status="planning")
    with engine.begin() as conn:
        conn.execute(
            insert(t.outbox).values(
                project_id=project,
                topic="request.submitted",
                dedupe_key=f"submitted:{request}",
                payload={"request_id": request},
            )
        )
    assert [relay(engine, REGISTRY) for _ in range(3)] == [0, 0, 0]
    with engine.connect() as conn:
        item = conn.execute(select(t.outbox).where(t.outbox.c.project_id == project)).one()
        assert item.tries == 3 and item.failed_at is not None
        assert conn.scalar(select(t.request.c.base_sha).where(t.request.c.id == request)) is None


def test_redeliver_service_pause_and_doing_job(engine, run_seed):
    from sqlalchemy import insert, update

    from aegisflow.db import tables as t
    from aegisflow.orchestration.relay import redeliver

    project, request, run = run_seed()
    with engine.begin() as conn:
        conn.execute(update(t.request).where(t.request.c.id == request).values(base_sha="a" * 40))
        assert defer_run(conn, project, run, 1)
        conn.execute(text("UPDATE procrastinate_jobs SET status = 'doing'"))
        conn.execute(update(t.service_state).values(paused=True))
        if not conn.scalar(text("SELECT count(*) FROM service_state")):
            conn.execute(insert(t.service_state).values(paused=True))
    assert redeliver(engine, REGISTRY) == 0
    with engine.begin() as conn:
        conn.execute(update(t.service_state).values(paused=False))
    assert redeliver(engine, REGISTRY) == 1
    assert redeliver(engine, REGISTRY) == 0
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM procrastinate_jobs WHERE status = 'todo'")) == 1


def test_redeliver_limit_serves_both_requests(engine, run_seed):
    from sqlalchemy import update

    from aegisflow.db import tables as t
    from aegisflow.orchestration.relay import redeliver

    first = run_seed()
    second = run_seed()
    with engine.begin() as conn:
        conn.execute(
            update(t.request).where(t.request.c.id.in_([first[1], second[1]])).values(base_sha="a" * 40)
        )
    assert redeliver(engine, REGISTRY, limit=1) == 1
    assert redeliver(engine, REGISTRY, limit=1) == 1
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT count(*) FROM procrastinate_jobs WHERE status = 'todo'")) == 2


def test_approved_plan_runs_to_pr_gate(client, signed_in, member_project, bind_repository, engine, tmp_path):
    from sqlalchemy import select

    from aegisflow.api.blobs import BlobStore
    from aegisflow.db import tables as t
    from aegisflow.db.engine import etag_of
    from tests.api.test_fake_planning import create_and_drain
    from tests.orchestration.conftest import run_jobs

    project = member_project("approved-plan")
    bind_repository(project)
    store = BlobStore(tmp_path)
    request = create_and_drain(client, signed_in, engine, store, project, drain=False)
    run_jobs(engine, store)
    with engine.connect() as conn:
        gate = conn.execute(select(t.gate).where(t.gate.c.project_id == project)).one()
    response = client.post(
        f"/api/v1/projects/{project}/requests/{request.id}/approvals",
        json={
            "gateRunId": gate.gate_run_id,
            "gate": "plan",
            "revision": gate.revision,
            "digest": gate.digest,
            "decision": "approve",
        },
        headers=signed_in
        | {"Idempotency-Key": "approve-plan", "If-Match": etag_of(gate.gate_run_id, gate.revision)},
    )
    assert response.status_code == 200
    run_jobs(engine, store)
    with engine.connect() as conn:
        runs = conn.execute(
            select(t.stage_run).where(t.stage_run.c.project_id == project).order_by(t.stage_run.c.seq)
        ).all()
        gates = conn.execute(
            select(t.gate).where(t.gate.c.project_id == project, t.gate.c.closed_at.is_(None))
        ).all()
        assert sum(g.kind == "pr" for g in gates) == 1
        assert conn.scalar(select(t.request.c.status).where(t.request.c.id == request.id)) == "pr_open"
        assert len({(r.step_index, r.task_id) for r in runs}) == len(runs)


def test_paused_job_resumes_and_runs_once(
    client, signed_in, member_project, bind_repository, engine, tmp_path
):
    from sqlalchemy import select

    from aegisflow.api.blobs import BlobStore
    from aegisflow.db import tables as t
    from aegisflow.db.engine import etag_of
    from aegisflow.execution.fake_adapter import FakeAdapter
    from aegisflow.orchestration.execute import run_stage
    from aegisflow.orchestration.policy import EnginePolicy
    from aegisflow.orchestration.relay import redeliver, relay
    from tests.api.test_fake_planning import create_and_drain
    from tests.orchestration.conftest import run_jobs

    project = member_project("pause-job")
    bind_repository(project)
    store = BlobStore(tmp_path)
    request = create_and_drain(client, signed_in, engine, store, project, drain=False)
    relay(engine, REGISTRY)
    relay(engine, REGISTRY)
    with engine.connect() as conn:
        current = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
        job = conn.execute(text("SELECT id, args FROM procrastinate_jobs WHERE status = 'todo'")).one()
    response = client.post(
        f"/api/v1/projects/{project}/requests/{request.id}/pause",
        json={"revision": current.revision},
        headers=signed_in
        | {"Idempotency-Key": "pause-job", "If-Match": etag_of(request.id, current.revision)},
    )
    assert response.status_code == 200
    adapter = FakeAdapter(REGISTRY)
    assert (
        run_stage(engine, store, adapter, REGISTRY, EnginePolicy(), project, job.args["run_id"], "worker")
        == "paused"
    )
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE procrastinate_jobs SET status = 'succeeded' WHERE id = :id"), {"id": job.id}
        )
        current = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
    response = client.post(
        f"/api/v1/projects/{project}/requests/{request.id}/resume",
        json={"revision": current.revision},
        headers=signed_in
        | {"Idempotency-Key": "resume-job", "If-Match": etag_of(request.id, current.revision)},
    )
    assert response.status_code == 200
    relay(engine, REGISTRY)
    redeliver(engine, REGISTRY)
    assert run_jobs(engine, store, adapter)
    with engine.connect() as conn:
        assert (
            len(conn.execute(select(t.attempt).where(t.attempt.c.stage_run_id == job.args["run_id"])).all())
            == 1
        )


def test_redeliver_ignores_undecided_gate(
    client, signed_in, member_project, bind_repository, engine, tmp_path
):
    from aegisflow.api.blobs import BlobStore
    from aegisflow.orchestration.relay import redeliver
    from tests.api.test_fake_planning import create_and_drain
    from tests.orchestration.conftest import run_jobs

    project = member_project("undecided-gate")
    bind_repository(project)
    store = BlobStore(tmp_path)
    create_and_drain(client, signed_in, engine, store, project, drain=False)
    run_jobs(engine, store)
    assert redeliver(engine, REGISTRY) == 0


def test_redeliver_legacy_approved_plan_schedules_next_once(
    client, signed_in, member_project, bind_repository, engine, tmp_path
):
    from sqlalchemy import select

    from aegisflow.api.blobs import BlobStore
    from aegisflow.db import tables as t
    from aegisflow.db.engine import etag_of
    from aegisflow.orchestration.relay import redeliver
    from tests.api.test_fake_planning import create_and_drain

    project = member_project("legacy-plan")
    bind_repository(project)
    request = create_and_drain(client, signed_in, engine, BlobStore(tmp_path), project)
    with engine.connect() as conn:
        gate = conn.execute(select(t.gate).where(t.gate.c.project_id == project)).one()
    response = client.post(
        f"/api/v1/projects/{project}/requests/{request.id}/approvals",
        json={
            "gateRunId": gate.gate_run_id,
            "gate": "plan",
            "revision": gate.revision,
            "digest": gate.digest,
            "decision": "approve",
        },
        headers=signed_in
        | {"Idempotency-Key": "approve-legacy", "If-Match": etag_of(gate.gate_run_id, gate.revision)},
    )
    assert response.status_code == 200
    assert redeliver(engine, REGISTRY) == 1
    assert redeliver(engine, REGISTRY) == 1
    assert redeliver(engine, REGISTRY) == 0
    with engine.connect() as conn:
        assert (
            len(
                conn.execute(
                    select(t.stage_run).where(
                        t.stage_run.c.project_id == project, t.stage_run.c.status == "queued"
                    )
                ).all()
            )
            == 1
        )
        assert conn.scalar(text("SELECT count(*) FROM procrastinate_jobs WHERE status = 'todo'")) == 1
