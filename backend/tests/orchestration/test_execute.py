import json

import pytest

from aegisflow.api.blobs import BlobStore
from aegisflow.contracts.base import canonical_json
from aegisflow.execution.fake_adapter import FakeAdapter
from aegisflow.orchestration.execute import run_stage
from aegisflow.orchestration.outputs import file_name
from aegisflow.orchestration.policy import EnginePolicy
from tests.orchestration.conftest import REGISTRY, expanded_stage


@pytest.mark.parametrize("manager_enabled", [False, True])
def test_no_suite_reason_reaches_request_and_attempt_event(
    engine, make_project, make_request, tmp_path, request, manager_enabled
):
    from datetime import UTC, datetime

    from sqlalchemy import select

    from aegisflow.contracts.entities import ErrorKind
    from aegisflow.db import tables as t
    from aegisflow.execution.adapter import StageResult
    from aegisflow.orchestration.schedule import schedule_next

    if not manager_enabled:
        request.getfixturevalue("manager_fix_off")
    project = make_project("no-suite")
    request_id = make_request(project, base_sha="a" * 40)
    with engine.begin() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request_id).with_for_update()).one()
        (run,) = schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC))

    class NoSuite(FakeAdapter):
        def run(self, stage_input, output_dir, stop):
            return StageResult(error_kind=ErrorKind.ENVIRONMENT_MISSING, block_reason="no_test_suite")

    run_stage(
        engine, BlobStore(tmp_path), NoSuite(REGISTRY), REGISTRY, EnginePolicy(), project, run, "worker"
    )
    with engine.connect() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request_id)).one()
        event = conn.execute(select(t.event).where(t.event.c.type == "stage.failed")).one()
        if manager_enabled:
            assert row.blocked_reason == "manager_fixing"
            case = conn.execute(select(t.manager_case).where(t.manager_case.c.request_id == request_id)).one()
            assert case.blocked_reason == "no_test_suite"
        else:
            assert row.blocked_reason == "no_test_suite"
        assert event.payload["detail"] == "no_test_suite"


def test_finished_run_returns_done(engine, run_seed, tmp_path):
    project, _, run = run_seed(run_status="succeeded")
    assert (
        run_stage(
            engine,
            BlobStore(tmp_path),
            FakeAdapter(REGISTRY),
            REGISTRY,
            EnginePolicy(),
            project,
            run,
            "worker",
        )
        == "done"
    )


def test_fake_stage_accepts_and_second_delivery_is_done(engine, make_project, make_request, tmp_path):
    from datetime import UTC, datetime

    from sqlalchemy import select

    from aegisflow.db import tables as t
    from aegisflow.orchestration.schedule import schedule_next

    project = make_project("execute")
    request_id = make_request(project, base_sha="a" * 40)
    with engine.begin() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request_id).with_for_update()).one()
        (run,) = schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC))
    store = BlobStore(tmp_path)
    received = []

    class CapturingAdapter(FakeAdapter):
        def run(self, stage_input, output_dir, stop):
            with engine.connect() as conn:
                assert (
                    conn.scalar(select(t.attempt.c.executor).where(t.attempt.c.id == stage_input.attempt_id))
                    == "simulated"
                )
            received.append((stage_input.carried_bases, stage_input.cli))
            return super().run(stage_input, output_dir, stop)

    adapter = CapturingAdapter(REGISTRY)
    assert run_stage(engine, store, adapter, REGISTRY, EnginePolicy(), project, run, "worker") == "accepted"
    from aegisflow.db import tables as t

    with engine.connect() as conn:
        stage_id = conn.scalar(select(t.stage_run.c.stage_id).where(t.stage_run.c.id == run))
        assert conn.scalar(select(t.attempt.c.outcome).where(t.attempt.c.stage_run_id == run)) == "passed"
    definition = REGISTRY.stages[stage_id]
    expected_cli = definition.cli.default if definition.kind == "llm" and definition.cli else None
    assert received == [((), expected_cli)]
    assert run_stage(engine, store, adapter, REGISTRY, EnginePolicy(), project, run, "worker") == "done"


def test_external_stop_crashes_attempt(engine, make_project, make_request, tmp_path):
    from datetime import UTC, datetime

    from sqlalchemy import select

    from aegisflow.db import tables as t
    from aegisflow.orchestration.schedule import schedule_next

    project = make_project("stopped")
    request_id = make_request(project, base_sha="a" * 40)
    with engine.begin() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request_id).with_for_update()).one()
        (run,) = schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC))
    outcome = run_stage(
        engine,
        BlobStore(tmp_path),
        FakeAdapter(REGISTRY),
        REGISTRY,
        EnginePolicy(),
        project,
        run,
        "worker",
        stop=lambda: True,
    )
    assert outcome == "stopped"
    with engine.connect() as conn:
        assert conn.scalar(select(t.attempt.c.error_kind).where(t.attempt.c.stage_run_id == run)) == "crash"


def test_heartbeat_keeps_lease_and_does_not_lock_request(engine, make_project, make_request, tmp_path):
    from datetime import UTC, datetime
    from threading import Event
    from time import sleep

    from sqlalchemy import select, text

    from aegisflow.db import tables as t
    from aegisflow.orchestration.schedule import schedule_next

    project = make_project("heartbeat")
    request = make_request(project, base_sha="a" * 40)
    with engine.begin() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request).with_for_update()).one()
        (run,) = schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC))
    entered = Event()

    class SlowAdapter(FakeAdapter):
        def run(self, stage_input, output_dir, stop):
            entered.set()
            with engine.begin() as conn:
                # Nhịp gia hạn khóa hàng này trong chốc lát; lượt chạy mà giữ suốt thì chờ quá hạn.
                conn.execute(text("SET LOCAL lock_timeout = '150ms'"))
                conn.execute(select(t.request).where(t.request.c.id == request).with_for_update()).one()
            sleep(1.5)
            return super().run(stage_input, output_dir, stop)

    policy = EnginePolicy.model_construct(heartbeat_s=0.05, lease_ttl_s=1)
    assert (
        run_stage(
            engine, BlobStore(tmp_path), SlowAdapter(REGISTRY), REGISTRY, policy, project, run, "worker"
        )
        == "accepted"
    )
    assert entered.is_set()


def test_lost_lease_stops_adapter_and_rejects_output(engine, make_project, make_request, tmp_path):
    from datetime import UTC, datetime
    from time import monotonic, sleep

    from sqlalchemy import func, select, update

    from aegisflow.db import tables as t
    from aegisflow.orchestration.schedule import schedule_next

    project = make_project("lost-lease")
    request = make_request(project, base_sha="a" * 40)
    with engine.begin() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request).with_for_update()).one()
        (run,) = schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC))

    class FencedAdapter(FakeAdapter):
        def run(self, stage_input, output_dir, stop):
            with engine.begin() as conn:
                conn.execute(update(t.request).where(t.request.c.id == request).values(policy_epoch=1))
            deadline = monotonic() + 2
            while not stop() and monotonic() < deadline:
                sleep(0.01)
            assert stop()
            return super().run(stage_input, output_dir, stop)

    policy = EnginePolicy.model_construct(heartbeat_s=0.05, lease_ttl_s=0.5)
    assert (
        run_stage(
            engine, BlobStore(tmp_path), FencedAdapter(REGISTRY), REGISTRY, policy, project, run, "worker"
        )
        == "rejected"
    )
    with engine.connect() as conn:
        assert (
            conn.scalar(
                select(func.count()).select_from(t.artifact).where(t.artifact.c.project_id == project)
            )
            == 0
        )
        assert (
            conn.scalar(
                select(func.count())
                .select_from(t.event)
                .where(t.event.c.project_id == project, t.event.c.type == "attempt.output_rejected")
            )
            == 1
        )


def test_owner_cancel_during_adapter_rejects_late_result(
    client, signed_in, member_project, engine, make_request, tmp_path
):
    from concurrent.futures import ThreadPoolExecutor
    from datetime import UTC, datetime
    from threading import Event

    from sqlalchemy import select

    from aegisflow.db import tables as t
    from aegisflow.db.engine import etag_of
    from aegisflow.orchestration.schedule import schedule_next

    project = member_project("cancel-running-adapter")
    request = make_request(project, status="running", base_sha="a" * 40)
    with engine.begin() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request).with_for_update()).one()
        (run,) = schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC))
    entered, release = Event(), Event()

    class HeldAdapter(FakeAdapter):
        def executor(self, stage_input):
            return "real"

        def run(self, stage_input, output_dir, stop):
            entered.set()
            assert release.wait(timeout=10)
            return super().run(stage_input, output_dir, stop)

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(
            run_stage,
            engine,
            BlobStore(tmp_path),
            HeldAdapter(REGISTRY),
            REGISTRY,
            EnginePolicy(),
            project,
            run,
            "worker",
        )
        assert entered.wait(timeout=10)
        with engine.connect() as conn:
            revision = conn.scalar(select(t.request.c.revision).where(t.request.c.id == request))
        response = client.post(
            f"/api/v1/projects/{project}/requests/{request}/cancel",
            json={"revision": revision},
            headers=signed_in
            | {"Idempotency-Key": "cancel-running-adapter", "If-Match": etag_of(request, revision)},
        )
        assert response.status_code == 200
        with engine.connect() as conn:
            attempt = conn.execute(select(t.attempt).where(t.attempt.c.stage_run_id == run)).one()
            assert (attempt.outcome, attempt.executor) == ("cancelled", "real")
        release.set()
        assert future.result(timeout=10) == "rejected"

    with engine.connect() as conn:
        attempt = conn.execute(select(t.attempt).where(t.attempt.c.stage_run_id == run)).one()
        assert (attempt.outcome, attempt.executor) == ("cancelled", "real")
        assert (
            conn.scalar(
                select(t.event.c.type).where(
                    t.event.c.project_id == project,
                    t.event.c.type == "attempt.output_rejected",
                    t.event.c.payload["attemptId"].astext == attempt.id,
                )
            )
            == "attempt.output_rejected"
        )


def test_adapter_crash_missing_output_and_stale_revision(
    engine, make_project, make_request, tmp_path, monkeypatch, caplog
):
    import threading
    from datetime import UTC, datetime

    from sqlalchemy import select

    from aegisflow.contracts.artifacts import ArtifactError
    from aegisflow.db import tables as t
    from aegisflow.execution.adapter import StageResult
    from aegisflow.orchestration.schedule import schedule_next

    message = "secret" + " text"
    initial_threads = set(threading.enumerate())
    for mode, expected in (
        ("crash", "crash"),
        ("missing", "artifact_invalid"),
        ("stale", "artifact_invalid"),
    ):
        project = make_project("error-" + mode)
        request = make_request(project, base_sha="a" * 40)
        with engine.begin() as conn:
            row = conn.execute(select(t.request).where(t.request.c.id == request).with_for_update()).one()
            (run,) = schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC))
        paths = []

        class BrokenAdapter(FakeAdapter):
            def __init__(self, registry, mode, paths):
                super().__init__(registry)
                self.mode = mode
                self.paths = paths

            def run(self, stage_input, output_dir, stop):
                self.paths.append(output_dir)
                if self.mode == "crash":
                    raise RuntimeError(message)
                if self.mode == "missing":
                    return StageResult()
                return super().run(stage_input, output_dir, stop)

        if mode == "stale":

            def stale(*args, **kwargs):
                raise ArtifactError("stale_revision")

            monkeypatch.setattr("aegisflow.orchestration.execute.accept", stale)
        assert (
            run_stage(
                engine,
                BlobStore(tmp_path),
                BrokenAdapter(REGISTRY, mode, paths),
                REGISTRY,
                EnginePolicy(),
                project,
                run,
                "worker",
            )
            == "failed"
        )
        with engine.connect() as conn:
            assert (
                conn.scalar(select(t.attempt.c.error_kind).where(t.attempt.c.stage_run_id == run)) == expected
            )
            for table in t.metadata.sorted_tables:
                rows = conn.execute(select(table)).all()
                assert all(message not in str(row) for row in rows)
        assert all(not path.exists() for path in paths)
        assert message not in caplog.text
        assert set(threading.enumerate()) <= initial_threads


def test_scripted_errors_are_recorded(engine, make_project, make_request, tmp_path):
    from datetime import UTC, datetime

    from sqlalchemy import select

    from aegisflow.contracts.entities import ErrorKind
    from aegisflow.db import tables as t
    from aegisflow.orchestration.schedule import schedule_next

    for kind in ErrorKind:
        project = make_project("script-" + kind.value)
        request = make_request(project, base_sha="a" * 40)
        with engine.begin() as conn:
            row = conn.execute(select(t.request).where(t.request.c.id == request).with_for_update()).one()
            (run,) = schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC))
            stage = conn.scalar(select(t.stage_run.c.stage_id).where(t.stage_run.c.id == run))
        adapter = FakeAdapter(REGISTRY, script={(stage, None, 1): kind})
        assert (
            run_stage(engine, BlobStore(tmp_path), adapter, REGISTRY, EnginePolicy(), project, run, "worker")
            == "failed"
        )
        with engine.connect() as conn:
            assert (
                conn.scalar(select(t.attempt.c.error_kind).where(t.attempt.c.stage_run_id == run))
                == kind.value
            )
            assert conn.scalar(select(t.attempt.c.outcome).where(t.attempt.c.stage_run_id == run)) == "failed"


@pytest.mark.parametrize("failures", [2, 3])
@pytest.mark.usefixtures("manager_fix_off")
def test_verify_reports_trigger_two_repairs_and_feedback(
    client, signed_in, member_project, bind_repository, engine, tmp_path, failures
):
    from sqlalchemy import select

    from aegisflow.db import tables as t
    from aegisflow.db.engine import etag_of
    from tests.api.test_fake_planning import create_and_drain
    from tests.orchestration.conftest import run_jobs

    project = member_project("report-repair")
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
        | {"Idempotency-Key": "repair-approve", "If-Match": etag_of(gate.gate_run_id, gate.revision)},
    )
    assert response.status_code == 200
    feedback = []

    class RecordingAdapter(FakeAdapter):
        def run(self, stage_input, output_dir, stop):
            if stage_input.stage_id == "implement":
                feedback.append(stage_input.feedback)
            return super().run(stage_input, output_dir, stop)

    adapter = RecordingAdapter(
        REGISTRY, script={("verify", "TASK-001", n): "report" for n in range(1, failures + 1)}
    )
    run_jobs(engine, store, adapter)
    assert len(feedback) == 3
    assert not feedback[0] and all("verify" in value for value in feedback[1:])
    with engine.connect() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
        assert row.extra_attempts == 2
        assert row.status == ("pr_open" if failures == 2 else "failed")
        if failures == 3:
            assert row.blocked_reason == "retry_limit"


def test_review_repairs_first_task_and_dependent_task(
    client, signed_in, member_project, bind_repository, engine, tmp_path
):
    from sqlalchemy import select

    from aegisflow.db import tables as t
    from aegisflow.db.engine import etag_of
    from tests.api.test_fake_planning import create_and_drain
    from tests.orchestration.conftest import run_jobs

    project = member_project("review-repair")
    bind_repository(project)
    store = BlobStore(tmp_path)
    request = create_and_drain(client, signed_in, engine, store, project, drain=False)
    adapter = FakeAdapter(
        REGISTRY, tasks={"TASK-001": (), "TASK-002": ("TASK-001",)}, script={("review", None, 1): "report"}
    )
    run_jobs(engine, store, adapter)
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
        | {"Idempotency-Key": "review-approve", "If-Match": etag_of(gate.gate_run_id, gate.revision)},
    )
    assert response.status_code == 200
    run_jobs(engine, store, adapter)
    assert adapter.calls[("implement", "TASK-001")] == 2
    assert adapter.calls[("implement", "TASK-002")] == 2
    with engine.connect() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
        assert row.status == "pr_open"
        evidence = conn.execute(
            select(t.artifact).where(t.artifact.c.request_id == request.id, t.artifact.c.kind == "evidence")
        ).one()
        report_ids = {
            r.id
            for r in conn.execute(
                select(t.artifact).where(t.artifact.c.request_id == request.id, t.artifact.c.kind == "review")
            ).all()
        }
        assert evidence.content["review_id"] in report_ids
        failed = conn.scalar(
            select(t.artifact.c.id)
            .join(
                t.stage_run,
                (t.stage_run.c.id == t.artifact.c.stage_run_id)
                & (t.stage_run.c.project_id == t.artifact.c.project_id),
            )
            .where(
                t.artifact.c.request_id == request.id,
                t.artifact.c.kind == "review",
                t.stage_run.c.status == "failed",
            )
        )
        assert failed in report_ids and evidence.content["review_id"] != failed


def test_security_report_blocks_request(client, signed_in, member_project, bind_repository, engine, tmp_path):
    from sqlalchemy import select

    from aegisflow.db import tables as t
    from aegisflow.db.engine import etag_of
    from tests.api.test_fake_planning import create_and_drain
    from tests.orchestration.conftest import run_jobs

    project = member_project("security-report")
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
        | {"Idempotency-Key": "security-approve", "If-Match": etag_of(gate.gate_run_id, gate.revision)},
    )
    assert response.status_code == 200
    run_jobs(engine, store, FakeAdapter(REGISTRY, script={("security", None, 1): "report"}))
    with engine.connect() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
        # Lỗi bảo mật nặng: hỏi chủ dự án ngay, không gọi model, không tự sửa.
        assert row.status == "blocked" and row.blocked_reason == "manager_question"
        assert conn.scalars(
            select(t.manager_question.c.code).where(t.manager_question.c.request_id == request.id)
        ).all() == ["security_high"]
        assert conn.execute(select(t.manager_call.c.id)).all() == []
        assert row.extra_attempts == 0
        assert conn.scalar(
            select(t.artifact.c.id).where(
                t.artifact.c.request_id == request.id, t.artifact.c.kind == "security"
            )
        )


@pytest.mark.parametrize(
    ("report_stage", "repair_stage"), [("design_check", "ui_prototype"), ("browser_qa", "implement")]
)
def test_ui_report_routes_to_repair(
    client, signed_in, member_project, bind_repository, engine, tmp_path, report_stage, repair_stage
):
    from sqlalchemy import select

    from aegisflow.db import tables as t
    from aegisflow.db.engine import etag_of
    from tests.api.test_fake_planning import create_and_drain
    from tests.orchestration.conftest import run_jobs

    project = member_project("ui-report-" + report_stage)
    bind_repository(project)
    store = BlobStore(tmp_path)
    request = create_and_drain(
        client, signed_in, engine, store, project, workflow="feature", touches_ui=True, drain=False
    )

    class ReportAdapter(FakeAdapter):
        def run(self, stage_input, output_dir, stop):
            result = super().run(stage_input, output_dir, stop)
            if report_stage == "browser_qa" and stage_input.stage_id == report_stage:
                path = output_dir / file_name(report_stage)
                report = json.loads(path.read_bytes())
                if not report["passed"]:
                    report["criteria"] = [dict(id="app", result="fail", note="app")]
                    path.write_bytes(canonical_json(report))
            return result

    adapter = ReportAdapter(REGISTRY, script={(report_stage, None, 1): "report"})
    for gate_kind in ("plan", "design"):
        run_jobs(engine, store, adapter)
        with engine.connect() as conn:
            gate = conn.execute(
                select(t.gate).where(
                    t.gate.c.project_id == project, t.gate.c.kind == gate_kind, t.gate.c.closed_at.is_(None)
                )
            ).one()
        response = client.post(
            f"/api/v1/projects/{project}/requests/{request.id}/approvals",
            json={
                "gateRunId": gate.gate_run_id,
                "gate": gate_kind,
                "revision": gate.revision,
                "digest": gate.digest,
                "decision": "approve",
            },
            headers=signed_in
            | {
                "Idempotency-Key": "ui-approve-" + gate_kind,
                "If-Match": etag_of(gate.gate_run_id, gate.revision),
            },
        )
        assert response.status_code == 200
    run_jobs(engine, store, adapter)
    with engine.connect() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
        assert row.status == "pr_open"
        assert row.extra_attempts == 1
        runs = conn.execute(
            select(t.stage_run).where(
                t.stage_run.c.request_id == request.id, t.stage_run.c.stage_id == repair_stage
            )
        ).all()
        assert len(runs) == 2


def test_attempt_records_only_the_declared_inputs_it_received(
    client, signed_in, member_project, bind_repository, engine, tmp_path
):
    from sqlalchemy import select

    from aegisflow.db import tables as t
    from tests.api.test_fake_planning import create_and_drain
    from tests.orchestration.conftest import run_jobs

    project = member_project("declared-inputs")
    bind_repository(project)
    store = BlobStore(tmp_path)
    create_and_drain(client, signed_in, engine, store, project, workflow="feature", drain=False)
    received = {}

    class RecordingAdapter(FakeAdapter):
        def run(self, stage_input, output_dir, stop):
            received[stage_input.attempt_id] = (stage_input.stage_id, stage_input.artifacts)
            return super().run(stage_input, output_dir, stop)

    run_jobs(engine, store, RecordingAdapter(REGISTRY))
    with engine.connect() as conn:
        for attempt in conn.execute(select(t.attempt).where(t.attempt.c.project_id == project)):
            if attempt.id not in received:
                continue
            stage_id, artifacts = received.pop(attempt.id)
            stage = REGISTRY.stages[stage_id]
            names = {name.split(".")[0] for name in (*stage.inputs, *stage.optional_inputs)}
            assert set(artifacts) <= names
            assert sorted(attempt.input_artifact_ids) == sorted(item.id for item in artifacts.values())
            if stage_id == "plan":
                assert set(artifacts) == {"context_pack", "requirements", "acceptance"}
    assert not received


def test_owner_feedback_uses_latest_decision_per_gate():
    from types import SimpleNamespace

    from aegisflow.orchestration.execute import _owner_feedback

    rows = (
        SimpleNamespace(gate="plan", decision="approved", id="d3", comment=None),
        SimpleNamespace(gate="pr", decision="rejected", id="d2", comment="new"),
        SimpleNamespace(gate="plan", decision="rejected", id="d1", comment="old"),
    )
    feedback = _owner_feedback(rows)
    assert feedback is not None and (feedback.gate, feedback.comment, feedback.decision_id) == (
        "pr",
        "new",
        "d2",
    )
    assert _owner_feedback((rows[0], rows[2])) is None


def test_design_thread_feedback_uses_the_decision_time(engine, make_project, make_request, owner, clock):
    from sqlalchemy import insert

    from aegisflow.db import tables
    from aegisflow.orchestration.execute import _design_threads_at

    project = make_project("feedback-at-decision")
    request = make_request(project)
    before, after = clock.now, clock.now.replace(year=clock.now.year + 1)
    with engine.begin() as conn:
        for thread_id, created_at, closed_at in (
            ("kept", before, None),
            ("later", after, None),
            ("closed-before", before, before),
            ("closed-after", before, after),
        ):
            conn.execute(
                insert(tables.design_thread).values(
                    project_id=project,
                    id=thread_id,
                    request_id=request,
                    target_kind="component",
                    target_id=thread_id,
                    opened_digest="a" * 64,
                    body="thread text",
                    created_by=owner,
                    created_at=created_at,
                    status="closed" if closed_at else "open",
                    closed_by=owner if closed_at else None,
                    closed_at=closed_at,
                    close_reason="done" if closed_at else None,
                )
            )
        found = _design_threads_at(conn, project, request, before)
    assert tuple(item.id for item in found) == ("closed-after", "kept")


@pytest.mark.parametrize("kind", ["real", "machine", "simulated", "unknown"])
def test_executor_is_visible_before_run(engine, make_project, make_request, tmp_path, kind):
    from datetime import UTC, datetime

    from sqlalchemy import select

    from aegisflow.db import tables as t
    from aegisflow.orchestration.schedule import schedule_next

    project = make_project("executor-" + kind)
    request = make_request(project, base_sha="a" * 40)
    with engine.begin() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request).with_for_update()).one()
        (run,) = schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC))

    class Adapter:
        def run(self, stage_input, output_dir, stop):
            with engine.connect() as conn:
                value = conn.scalar(
                    select(t.attempt.c.executor).where(t.attempt.c.id == stage_input.attempt_id)
                )
            assert value == kind
            return FakeAdapter(REGISTRY).run(stage_input, output_dir, stop)

    class KnownAdapter(Adapter):
        def executor(self, stage_input):
            return kind

    adapter = Adapter() if kind == "unknown" else KnownAdapter()
    assert (
        run_stage(engine, BlobStore(tmp_path), adapter, REGISTRY, EnginePolicy(), project, run, "worker")
        == "accepted"
    )
    with engine.connect() as conn:
        row = conn.execute(select(t.attempt).where(t.attempt.c.stage_run_id == run)).one()
        assert (row.executor, row.outcome) == (kind, "passed")


def test_lost_lease_before_executor_record_does_not_run(engine, make_project, make_request, tmp_path):
    from datetime import UTC, datetime

    from sqlalchemy import select, update

    from aegisflow.db import tables as t
    from aegisflow.orchestration.schedule import schedule_next

    project = make_project("lost-before-executor")
    request = make_request(project, base_sha="a" * 40)
    with engine.begin() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request).with_for_update()).one()
        (run,) = schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC))
    called = []

    class Adapter:
        def executor(self, stage_input):
            with engine.begin() as conn:
                conn.execute(update(t.request).where(t.request.c.id == request).values(policy_epoch=1))
            return "real"

        def run(self, stage_input, output_dir, stop):
            called.append(True)
            return FakeAdapter(REGISTRY).run(stage_input, output_dir, stop)

    assert (
        run_stage(engine, BlobStore(tmp_path), Adapter(), REGISTRY, EnginePolicy(), project, run, "worker")
        == "rejected"
    )
    assert called == []
    with engine.connect() as conn:
        assert conn.scalar(select(t.attempt.c.executor).where(t.attempt.c.stage_run_id == run)) == "unknown"


def test_real_executor_retry_records_failed_then_passed(engine, make_project, make_request, tmp_path):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import select, update

    from aegisflow.contracts.entities import ErrorKind
    from aegisflow.db import tables as t
    from aegisflow.orchestration.schedule import schedule_next

    project = make_project("real-retry")
    request = make_request(project, base_sha="a" * 40)
    with engine.begin() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request).with_for_update()).one()
        (run,) = schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC))
        stage = conn.scalar(select(t.stage_run.c.stage_id).where(t.stage_run.c.id == run))

    class RealAdapter(FakeAdapter):
        def executor(self, stage_input):
            return "real"

    adapter = RealAdapter(REGISTRY, script={(stage, None, 1): ErrorKind.CRASH})
    store = BlobStore(tmp_path)
    assert run_stage(engine, store, adapter, REGISTRY, EnginePolicy(), project, run, "worker") == "failed"
    with engine.begin() as conn:
        conn.execute(
            update(t.stage_run)
            .where(t.stage_run.c.id == run)
            .values(not_before=datetime.now(UTC) - timedelta(seconds=1))
        )
    assert run_stage(engine, store, adapter, REGISTRY, EnginePolicy(), project, run, "worker") == "accepted"
    with engine.connect() as conn:
        attempts = conn.execute(
            select(t.attempt).where(t.attempt.c.stage_run_id == run).order_by(t.attempt.c.generation)
        ).all()
    assert [(row.executor, row.outcome) for row in attempts] == [("real", "failed"), ("real", "passed")]


def test_replanner_receives_the_rejected_plan_version(engine, task_run_seed, tmp_path):
    from uuid import uuid4

    from sqlalchemy import insert, select, update

    from aegisflow.db import tables as t
    from tests.orchestration.test_claim_route import account, profile
    from tests.orchestration.test_unfinished_diff import Interrupted, go

    profile(engine, "claude")
    with engine.begin() as conn:
        project, request, _, _, _ = task_run_seed(conn)
        task_run_seed.approve(conn)
        conn.execute(update(t.approval).where(t.approval.c.request_id == request).values(decision="rejected"))
        plan = dict(conn.execute(select(t.plan).where(t.plan.c.request_id == request)).one()._mapping)
        conn.execute(insert(t.plan).values(plan | {"version": 2, "payload": {"newer": True}}))
        stage, step_index = expanded_stage("planner")
        run = uuid4().hex
        conn.execute(
            insert(t.stage_run).values(
                project_id=project,
                request_id=request,
                id=run,
                stage_id=stage,
                scope="request",
                revision=1,
                status="queued",
                step_index=step_index,
            )
        )
        conn.execute(
            update(t.request).where(t.request.c.id == request).values(status="planning", base_sha="a" * 40)
        )
        account(conn, position=1)
        account(conn, position=2)
    adapter = Interrupted(engine)
    assert go(engine, BlobStore(tmp_path), adapter, project, run) == "failed"
    assert adapter.seen[0].previous_plan == canonical_json(plan["payload"])


def test_retry_receives_last_failure_cause(db, engine, run_seed, task_run_seed, tmp_path):
    from aegisflow.contracts.entities import ErrorKind
    from aegisflow.execution.adapter import LastError
    from tests.orchestration.test_unfinished_diff import Interrupted, account_case, go

    project, _, run = account_case(db, run_seed, task_run_seed)
    store = BlobStore(tmp_path)

    class Failing(Interrupted):
        def run(self, stage_input, output_dir, stop):
            result = super().run(stage_input, output_dir, stop)
            if stage_input.generation == 1:
                return result.model_copy(
                    update={"cause": LastError(code="scope_violation", items=("outside.py",))}
                )
            return result

    adapter = Failing(engine, kind=ErrorKind.TIMEOUT)
    assert go(engine, store, adapter, project, run) == "failed"
    assert go(engine, store, adapter, project, run) == "accepted"
    assert adapter.seen[1].last_error == LastError(code="scope_violation", items=("outside.py",))


def test_no_change_event_contains_omitted_count(db, engine, run_seed, task_run_seed, tmp_path):
    from sqlalchemy import select

    from aegisflow.contracts.entities import ErrorKind
    from aegisflow.db import tables as t
    from aegisflow.execution.adapter import LastError, StageResult
    from tests.orchestration.test_unfinished_diff import Interrupted, account_case, close_runtime, go

    project, _, run = account_case(db, run_seed, task_run_seed)

    class NoChange(Interrupted):
        def run(self, stage_input, output_dir, stop):
            self.seen.append(stage_input)
            close_runtime(self.engine, stage_input)
            return StageResult(
                error_kind=ErrorKind.NO_CHANGE, cause=LastError(code="no_change", items=("omitted_files=1",))
            )

    adapter = NoChange(engine)
    store = BlobStore(tmp_path)
    assert go(engine, store, adapter, project, run) == "failed"
    with engine.connect() as conn:
        events = conn.scalars(select(t.event.c.payload).where(t.event.c.type == "stage.failed")).all()
    assert events[-1]["cause"] == {"code": "no_change", "items": ["omitted_files=1"]}


def test_second_failure_replaces_first_and_masks_event(db, engine, run_seed, task_run_seed, tmp_path):
    from sqlalchemy import select

    from aegisflow.contracts.entities import ErrorKind
    from aegisflow.db import tables as t
    from aegisflow.execution.adapter import LastError, StageResult
    from aegisflow.runtime.refusal import Refusal
    from tests.orchestration.test_unfinished_diff import Interrupted, account_case, close_runtime, go

    project, _, run = account_case(db, run_seed, task_run_seed)
    store = BlobStore(tmp_path)
    secret = "ghp_" + "q" * 36

    class Failing(Interrupted):
        def run(self, stage_input, output_dir, stop):
            self.seen.append(stage_input)
            if stage_input.generation <= 2:
                close_runtime(self.engine, stage_input)
                code = "scope_violation" if stage_input.generation == 1 else "empty_patch"
                return StageResult(
                    error_kind=ErrorKind.QUOTA if stage_input.generation == 1 else ErrorKind.TIMEOUT,
                    refusal=Refusal(kind="quota", source="claude_rate_limit")
                    if stage_input.generation == 1
                    else None,
                    cause=LastError(code=code, items=(secret,) if stage_input.generation == 1 else ()),
                )
            return self.fake.run(stage_input, output_dir, stop)

    adapter = Failing(engine)
    assert go(engine, store, adapter, project, run) == "failed"
    assert go(engine, store, adapter, project, run) == "failed"
    assert adapter.seen[1].last_error.code == "scope_violation"
    leaked = secret in str(adapter.seen[1].last_error.items)
    assert not leaked
    assert go(engine, store, adapter, project, run) == "accepted"
    assert adapter.seen[2].last_error.code == "empty_patch"
    with engine.connect() as conn:
        events = (
            conn.execute(
                select(t.event.c.payload).where(
                    t.event.c.project_id == project, t.event.c.type == "stage.failed"
                )
            )
            .scalars()
            .all()
        )
    leaked = secret in str(events)
    assert not leaked


def test_review_report_reaches_every_named_task(
    client, signed_in, member_project, bind_repository, engine, tmp_path
):
    from sqlalchemy import update

    from aegisflow.contracts.artifacts import Review
    from aegisflow.contracts.entities import ErrorKind
    from aegisflow.db import tables as t
    from tests.api.test_fake_planning import create_and_drain
    from tests.orchestration.conftest import run_jobs
    from tests.orchestration.qa_repair_support import _approve, _waiting_gate

    class Recording(FakeAdapter):
        def __init__(self):
            super().__init__(
                REGISTRY,
                tasks={"TASK-001": (), "TASK-002": (), "TASK-003": ()},
                script={("review", None, 1): "report", ("implement", "TASK-001", 2): ErrorKind.TIMEOUT},
            )
            self.repairs = []

        def run(self, stage_input, output_dir, stop):
            data, output = stage_input, output_dir
            if data.task_key and data.stage_id == REGISTRY.workflows[data.workflow].per_task[0]:
                self.repairs.append((data.task_key, tuple(data.feedback)))
            result = super().run(data, output, stop)
            path = output / file_name("review")
            if path.exists():
                review = Review.model_validate_json(path.read_bytes())
                if review.must_fix:
                    finding = review.must_fix[0]
                    review = review.model_copy(
                        update={"must_fix": (finding, finding.model_copy(update={"task_key": "TASK-003"}))}
                    )
                    path.write_text(review.model_dump_json())
            return result

    project = member_project("all-repair-reports")
    bind_repository(project)
    store = BlobStore(tmp_path / "store")
    request = create_and_drain(client, signed_in, engine, store, project, drain=False)
    adapter = Recording()
    run_jobs(engine, store, adapter)
    _approve(client, signed_in, project, request.id, _waiting_gate(engine, request.id))

    def no_wait():
        with engine.begin() as conn:
            conn.execute(update(t.stage_run).values(not_before=None))

    run_jobs(engine, store, adapter, on_job_done=no_wait)
    assert adapter.repairs == [
        ("TASK-001", ()),
        ("TASK-002", ()),
        ("TASK-003", ()),
        ("TASK-001", ("review",)),
        # Lượt sửa bị ngắt: lần thử lại vẫn phải biết cần sửa gì.
        ("TASK-001", ("review",)),
        ("TASK-002", ()),
        ("TASK-003", ("review",)),
    ]


@pytest.mark.parametrize(
    ("named", "case"),
    [
        (("TASK-001",), "owner"),
        (("TASK-001",), "independent"),
        (("TASK-001", "TASK-003"), "independent"),
        (("TASK-001",), "dependent"),
        (("TASK-001",), "transitive"),
        (("TASK-001",), "conflict"),
        (("TASK-001",), "invalid_handoff"),
        (("TASK-001",), "reuse_error"),
        (("TASK-001",), "verify_fail"),
        (("TASK-001",), "accept_error"),
        (("TASK-001",), "two_workers"),
        (("TASK-001",), "lost_lease"),
        (("TASK-001",), "stale_claim"),
    ],
)
@pytest.mark.parametrize("manager_enabled", (False, True))
def test_independent_repair_reuses_clean_checkpoints(
    client,
    signed_in,
    member_project,
    bind_repository,
    engine,
    tmp_path,
    monkeypatch,
    named,
    case,
    request,
    manager_enabled,
):
    from datetime import UTC, datetime

    if case == "owner" and not manager_enabled:
        request.getfixturevalue("manager_fix_off")

    from sqlalchemy import select, update

    from aegisflow.contracts.artifacts import Handoff, Plan, Review, digest_of
    from aegisflow.db import tables as t
    from aegisflow.delivery.git import _run, run_git
    from aegisflow.execution.task_source import load_candidate, load_task_source
    from tests.api.test_fake_planning import create_and_drain
    from tests.delivery.test_checkpoints import patch
    from tests.orchestration.conftest import run_jobs
    from tests.orchestration.qa_repair_support import _approve, _waiting_gate

    repo = tmp_path / "repo"
    repo.mkdir()
    run_git(repo, "init", "--bare", "--quiet")
    blob = (
        run_git(repo, "hash-object", "-w", "--stdin", input=b"def app():\n    return True\n").decode().strip()
    )
    tree = run_git(repo, "mktree", input=f"100644 blob {blob}\tapp.py\n".encode()).decode().strip()
    env = {
        f"GIT_{role}_{key}": value
        for role in ("AUTHOR", "COMMITTER")
        for key, value in (("NAME", "Test"), ("EMAIL", "test@localhost"), ("DATE", "1767225600 +0000"))
    }
    base = _run(repo, ("commit-tree", tree), b"base", None, 60, 1024, env).decode().strip()
    project = member_project("reuse-independent")
    bind_repository(project, clone_path=str(repo))
    store = BlobStore(tmp_path / "store")

    class Recording(FakeAdapter):
        def __init__(self):
            super().__init__(
                REGISTRY,
                tasks={
                    "TASK-001": (),
                    "TASK-002": ("TASK-001",) if case in ("dependent", "transitive") else (),
                    "TASK-003": ("TASK-002",) if case == "transitive" else (),
                },
                script={("review", None, 1): "report"},
            )
            self.feedbacks = []

        def run(self, stage_input, output_dir, stop):
            data, output = stage_input, output_dir
            result = super().run(data, output, stop)
            if (output / file_name("plan")).exists():
                path = output / file_name("plan")
                plan = Plan.model_validate_json(path.read_bytes())
                plan = plan.model_copy(
                    update={
                        "tasks": tuple(
                            task.model_copy(update={"allowed_files": (f"{task.key}.txt",)})
                            for task in plan.tasks
                        )
                    }
                )
                path.write_text(
                    plan.model_copy(update={"digest": digest_of(plan, {"digest"})}).model_dump_json()
                )
            if (output / file_name("diff")).exists():
                assert data.task_key is not None
                self.feedbacks.append((data.task_key, tuple(data.feedback)))
                source = load_task_source(engine, store, clone=repo, stage_input=data)
                from aegisflow.delivery.git import apply_patch, commit_tree

                assert source is not None
                if source.seed is None:
                    own = patch(f"{data.task_key}.txt", "first")
                else:
                    own = source.seed.replace(b"+first", b"+repaired")
                (output / file_name("diff")).write_bytes(own)
                (output / file_name("handoff")).write_text(
                    Handoff(
                        task_key=data.task_key,
                        changed_files=(f"{data.task_key}.txt",),
                        decisions=(),
                        open_questions=(),
                        tests_added=(),
                    ).model_dump_json()
                )
                head = commit_tree(
                    repo,
                    apply_patch(repo, source.start_sha, own),
                    source.start_sha,
                    message="task",
                    at=datetime(2026, 1, 1, tzinfo=UTC),
                )
                result = result.model_copy(update={"head_sha": head})
            path = output / file_name("review")
            if path.exists():
                report = Review.model_validate_json(path.read_bytes())
                if report.must_fix:
                    report = report.model_copy(
                        update={
                            "must_fix": tuple(
                                report.must_fix[0].model_copy(update={"task_key": key, "file": f"{key}.txt"})
                                for key in named
                            )
                        }
                    )
                    path.write_text(report.model_dump_json())
                    if case in ("conflict", "invalid_handoff"):
                        kind = "diff" if case == "conflict" else "handoff"
                        with engine.begin() as conn:
                            row = conn.execute(
                                select(t.artifact)
                                .join(
                                    t.task,
                                    (t.task.c.project_id == t.artifact.c.project_id)
                                    & (t.task.c.id == t.artifact.c.task_id),
                                )
                                .where(
                                    t.artifact.c.request_id == data.request_id,
                                    t.task.c.key == "TASK-002",
                                    t.artifact.c.kind == kind,
                                )
                            ).one()
                            if case == "conflict":
                                content = (
                                    b"diff --git a/TASK-002.txt b/TASK-002.txt\n"
                                    b"--- a/TASK-002.txt\n+++ b/TASK-002.txt\n"
                                    b"@@ -1 +1 @@\n-missing\n+conflict\n"
                                )
                                payload = None
                            else:
                                payload = dict(row.content) | {"changed_files": ["other.txt"]}
                                content = canonical_json(payload)
                            digest = store.write(content)
                            conn.execute(
                                update(t.artifact)
                                .where(t.artifact.c.id == row.id)
                                .values(
                                    blob_sha256=digest,
                                    sha256=digest,
                                    size_bytes=len(content),
                                    content=payload,
                                )
                            )
            if data.task_key is None and (output / file_name("verify")).exists():
                candidate = load_candidate(engine, store, clone=repo, stage_input=data)
                path = output / file_name("verify")
                path.write_text(json.dumps(json.loads(path.read_bytes()) | {"head_sha": candidate.head_sha}))
                result = result.model_copy(update={"head_sha": candidate.head_sha})
            return result

    request = create_and_drain(client, signed_in, engine, store, project, drain=False)
    with engine.begin() as conn:
        conn.execute(update(t.request).where(t.request.c.id == request.id).values(base_sha=base))
    adapter = Recording()
    verify = REGISTRY.workflows[request.workflow].per_task[-1]
    if case == "verify_fail":
        adapter.script[(verify, "TASK-002", 2)] = "report"
    if case == "reuse_error":
        from aegisflow.execution import reuse

        original = reuse.load_task_source

        def unavailable(*args, **kwargs):
            if kwargs["stage_input"].task_key == "TASK-002":
                raise OSError("unavailable")
            return original(*args, **kwargs)

        monkeypatch.setattr(reuse, "load_task_source", unavailable)
    run_jobs(engine, store, adapter)
    _approve(client, signed_in, project, request.id, _waiting_gate(engine, request.id))
    if case == "owner":
        with engine.begin() as conn:
            conn.execute(update(t.request).where(t.request.c.id == request.id).values(extra_attempts=4))
    from aegisflow.orchestration import execute

    original_accept = execute.accept
    injected = []
    if case in ("accept_error", "lost_lease"):

        def intercepted(conn, lease, outputs, **kwargs):
            candidate = kwargs.get("reuse")
            if candidate and not injected:
                injected.append(lease)
                if case == "accept_error":
                    from aegisflow.contracts.artifacts import ArtifactError

                    raise ArtifactError("artifact_invalid")
                from sqlalchemy import func, text

                conn.execute(
                    update(t.attempt)
                    .where(t.attempt.c.id == lease.attempt_id)
                    .values(lease_expires_at=func.clock_timestamp() - text("interval '1 second'"))
                )
            return original_accept(conn, lease, outputs, **kwargs)

        monkeypatch.setattr(execute, "accept", intercepted)
    original_prepare = execute.prepare_reuse
    if case == "stale_claim":

        def stale(*args, **kwargs):
            candidate = original_prepare(*args, **kwargs)
            if candidate and not injected:
                injected.append(candidate)
                with engine.begin() as conn:
                    conn.execute(
                        update(t.request)
                        .where(t.request.c.id == request.id)
                        .values(policy_epoch=t.request.c.policy_epoch + 1, revision=t.request.c.revision + 1)
                    )
            return candidate

        monkeypatch.setattr(execute, "prepare_reuse", stale)
    if case == "two_workers":
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        class Ready(Exception):
            pass

        pending = []

        def defer(*args, **kwargs):
            candidate = original_prepare(*args, **kwargs)
            if candidate:
                pending.append((args, candidate))
                raise Ready
            return candidate

        monkeypatch.setattr(execute, "prepare_reuse", defer)
        with pytest.raises(Ready):
            run_jobs(engine, store, adapter)
        args, candidate = pending[0]
        target_run = args[4]
        barrier = Barrier(2)

        def shared(*args, **kwargs):
            if args[4] == target_run:
                barrier.wait(timeout=15)
                return candidate
            return original_prepare(*args, **kwargs)

        monkeypatch.setattr(execute, "prepare_reuse", shared)
        with engine.connect() as conn:
            pinned = conn.scalar(select(t.request.c.agent_version).where(t.request.c.id == request.id))
        policy = EnginePolicy(select_accounts=True, subject_version=pinned)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(
                    run_stage, engine, store, adapter, REGISTRY, policy, project, target_run, f"worker-{i}"
                )
                for i in range(2)
            ]
            assert sorted(future.result(timeout=30) for future in futures) == ["accepted", "done"]
        monkeypatch.setattr(execute, "prepare_reuse", original_prepare)
        with engine.connect() as conn:
            assert (
                len(conn.execute(select(t.attempt).where(t.attempt.c.stage_run_id == target_run)).all()) == 1
            )
    run_jobs(engine, store, adapter)
    if case == "owner":
        from aegisflow.db.engine import etag_of

        manager_case = None
        with engine.connect() as conn:
            failed = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
            if manager_enabled:
                assert failed.status == "blocked" and failed.blocked_reason == "manager_fixing"
                manager_case = conn.execute(
                    select(t.manager_case).where(t.manager_case.c.request_id == request.id)
                ).one()
                assert manager_case.blocked_reason == "retry_limit"
            else:
                assert failed.status == "failed" and failed.blocked_reason == "retry_limit"
        response = client.post(
            f"/api/v1/projects/{project}/requests/{request.id}/retry",
            json={"revision": failed.revision},
            headers=signed_in
            | {"Idempotency-Key": "retry-owner-reuse", "If-Match": etag_of(request.id, failed.revision)},
        )
        assert response.status_code == 200
        if manager_enabled:
            assert manager_case is not None
            with engine.connect() as conn:
                assert (
                    conn.scalar(select(t.manager_case.c.state).where(t.manager_case.c.id == manager_case.id))
                    == "stopped"
                )
        run_jobs(engine, store, adapter)
    if case == "lost_lease":
        assert len(injected) == 1
        lease = injected[0]
        with engine.connect() as conn:
            assert (
                conn.scalar(select(t.stage_run.c.status).where(t.stage_run.c.id == lease.run_id)) == "running"
            )
            assert (
                conn.scalar(select(t.artifact.c.id).where(t.artifact.c.stage_run_id == lease.run_id)) is None
            )
            assert (
                conn.scalar(
                    select(t.event.c.type).where(
                        t.event.c.project_id == project,
                        t.event.c.type == "attempt.output_rejected",
                        t.event.c.payload["attemptId"].astext == lease.attempt_id,
                    )
                )
                == "attempt.output_rejected"
            )
            assert (
                conn.scalar(select(t.reservation.c.id).where(t.reservation.c.attempt_id == lease.attempt_id))
                is None
            )
            assert (
                conn.scalar(
                    select(t.usage_record.c.id).where(t.usage_record.c.attempt_id == lease.attempt_id)
                )
                is None
            )
            assert conn.scalar(select(t.request.c.extra_attempts).where(t.request.c.id == request.id)) == 1
        assert adapter.calls[(REGISTRY.workflows[request.workflow].per_task[0], "TASK-002")] == 1
        return
    implement = REGISTRY.workflows[request.workflow].per_task[0]
    verify = REGISTRY.workflows[request.workflow].per_task[-1]
    called = set(named) | (
        {"TASK-002"}
        if case
        in (
            "dependent",
            "transitive",
            "conflict",
            "invalid_handoff",
            "reuse_error",
            "verify_fail",
            "accept_error",
            "stale_claim",
        )
        else set()
    )
    if case in ("transitive", "verify_fail", "stale_claim"):
        called.add("TASK-003")
    assert [adapter.calls[(implement, key)] for key in adapter.tasks] == [
        2 if key in called else 1 for key in adapter.tasks
    ]
    assert all(
        adapter.calls[(verify, key)] == (3 if case == "verify_fail" and key == "TASK-002" else 2)
        for key in adapter.tasks
    )
    assert adapter.feedbacks[3:] == [
        (
            key,
            ("review",)
            if key in named
            else ("verify",)
            if case == "verify_fail" and key == "TASK-002"
            else (),
        )
        for key in adapter.tasks
        if key in called
    ]
    with engine.connect() as conn:
        current = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
        assert current.status == "pr_open"
        assert current.extra_attempts == (4 if case == "owner" else 2 if case == "verify_fail" else 1)
        implement_attempts = conn.execute(
            select(t.attempt)
            .join(
                t.stage_run,
                (t.stage_run.c.project_id == t.attempt.c.project_id)
                & (t.stage_run.c.id == t.attempt.c.stage_run_id),
            )
            .where(t.attempt.c.request_id == request.id, t.stage_run.c.stage_id == implement)
        ).all()
        assert all(row.outcome == "passed" for row in implement_attempts)
        assert len(implement_attempts) == 6 + (1 if case == "verify_fail" else 0)
        reused = (
            conn.execute(
                select(t.event.c.payload).where(
                    t.event.c.project_id == project,
                    t.event.c.type == "stage.succeeded",
                    t.event.c.payload["reused"].astext == "true",
                )
            )
            .scalars()
            .all()
        )
        assert len(reused) == 3 - len(called) + (1 if case == "verify_fail" else 0)
        for payload in reused:
            attempt = conn.execute(select(t.attempt).where(t.attempt.c.id == payload["attemptId"])).one()
            assert attempt.cli is None and attempt.account_id is None
            assert payload["reusedAttemptId"] != attempt.id
            assert (
                conn.scalar(select(t.usage_record.c.id).where(t.usage_record.c.attempt_id == attempt.id))
                is None
            )
            assert (
                conn.scalar(
                    select(t.reservation.c.id).where(
                        t.reservation.c.attempt_id == attempt.id, t.reservation.c.status == "held"
                    )
                )
                is None
            )
    for key in adapter.tasks:
        assert run_git(repo, "show", f"{current.head_sha}:{key}.txt") == (
            b"repaired\n" if key in called and not (case == "conflict" and key == "TASK-002") else b"first\n"
        )


def test_final_verify_routes_to_owner_and_gives_report(
    client, signed_in, member_project, bind_repository, engine, tmp_path
):
    from sqlalchemy import select

    from aegisflow.contracts.artifacts import Plan, Verify, VerifyCommand, VerifySuite, digest_of
    from aegisflow.db import tables as t
    from aegisflow.db.engine import etag_of
    from aegisflow.orchestration.outputs import file_name
    from tests.api.test_fake_planning import create_and_drain
    from tests.orchestration.conftest import run_jobs

    class Adapter(FakeAdapter):
        def __init__(self):
            super().__init__(REGISTRY, tasks={"TASK-001": (), "TASK-002": ()})
            self.feedbacks = []

        def run(self, stage_input, output_dir, stop):
            if stage_input.stage_id == "implement":
                self.feedbacks.append((stage_input.task_key, stage_input.feedback))
            result = super().run(stage_input, output_dir, stop)
            if stage_input.stage_id == "plan":
                path = output_dir / file_name("plan")
                plan = Plan.model_validate_json(path.read_bytes())
                a, b = plan.tasks
                b = b.model_copy(update={"allowed_files": ("other.py",)})
                plan = plan.model_copy(update={"tasks": (a, b)})
                path.write_text(
                    plan.model_copy(update={"digest": digest_of(plan, {"digest"})}).model_dump_json()
                )
            if (
                stage_input.stage_id == "verify"
                and stage_input.task_key is None
                and self.calls[("verify", None)] == 1
            ):
                path = output_dir / file_name("verify")
                verify = Verify.model_validate_json(path.read_bytes())
                suite = VerifySuite(
                    id="unit",
                    executed=1,
                    passed=0,
                    failed=1,
                    skipped=0,
                    test_ids=("README.md::test_bad",),
                    failed_ids=("README.md::test_bad",),
                )
                command = VerifyCommand(
                    cmd="unit", exit_code=1, duration_s=1, output_tail="expected 1, got 2"
                )
                path.write_text(
                    verify.model_copy(
                        update={"commands": (command,), "suites": (suite,), "passed": False}
                    ).model_dump_json()
                )
            return result

    project = member_project("verify-owner")
    bind_repository(project)
    store = BlobStore(tmp_path)
    request = create_and_drain(client, signed_in, engine, store, project, drain=False)
    adapter = Adapter()
    run_jobs(engine, store, adapter)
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
        | {"Idempotency-Key": "verify-owner", "If-Match": etag_of(gate.gate_run_id, gate.revision)},
    )
    assert response.status_code == 200
    run_jobs(engine, store, adapter)
    repairs = [(key, feedback) for key, feedback in adapter.feedbacks if "verify" in feedback]
    assert len(repairs) == 1 and repairs[0][0] == "TASK-001"
    assert b"README.md::test_bad" in repairs[0][1]["verify"].content
    assert b"expected 1, got 2" in repairs[0][1]["verify"].content


@pytest.mark.parametrize("choice", [None, "auto"])
def test_worker_intake_output_matches_request_generation(
    engine, make_project, make_request, bind_repository, tmp_path, choice
):
    from datetime import UTC, datetime

    from sqlalchemy import select, update

    from aegisflow.db import tables as t
    from aegisflow.orchestration.schedule import schedule_next

    project = make_project("intake-facts")
    binding = bind_repository(project)
    with engine.connect() as conn:
        base = conn.scalar(
            select(t.repository_binding.c.remote_sha).where(t.repository_binding.c.id == binding)
        )
    request_id = make_request(project, base_sha=base)
    with engine.begin() as conn:
        conn.execute(update(t.request).where(t.request.c.id == request_id).values(design_choice=choice))
        row = conn.execute(select(t.request).where(t.request.c.id == request_id).with_for_update()).one()
        (context_run,) = schedule_next(conn, row, registry=REGISTRY, now=datetime.now(UTC))
    store = BlobStore(tmp_path)

    class AgentWithCorrection(FakeAdapter):
        def run(self, stage_input, output_dir, stop):
            result = super().run(stage_input, output_dir, stop)
            facts_path = output_dir / file_name("intake_facts")
            if facts_path.exists():
                from aegisflow.context.outputs import OutputRejected
                from aegisflow.runtime.submit import OutputBox

                box = OutputBox(frozenset({"intake_facts"}))
                with pytest.raises(OutputRejected) as error:
                    box.submit("intake_facts", '{"changes_data":false}')
                assert any(item.code == "required" for item in error.value.problems)
                assert box.missing() == ("intake_facts",)
                box.submit("intake_facts", facts_path.read_text())
                assert not box.missing()
            return result

    adapter = AgentWithCorrection(REGISTRY)
    assert (
        run_stage(engine, store, adapter, REGISTRY, EnginePolicy(), project, context_run, "worker")
        == "accepted"
    )
    with engine.connect() as conn:
        intake_run = conn.scalar(
            select(t.stage_run.c.id).where(
                t.stage_run.c.request_id == request_id, t.stage_run.c.stage_id == "intake"
            )
        )
    assert intake_run is not None
    assert (
        run_stage(engine, store, adapter, REGISTRY, EnginePolicy(), project, intake_run, "worker")
        == "accepted"
    )
    with engine.connect() as conn:
        names = set(conn.scalars(select(t.artifact.c.kind).where(t.artifact.c.stage_run_id == intake_run)))
        facts = conn.scalar(
            select(t.artifact.c.content).where(
                t.artifact.c.stage_run_id == intake_run, t.artifact.c.kind == "intake_facts"
            )
        )
    assert names == (
        {"requirements", "acceptance", "intake_facts"} if choice else {"requirements", "acceptance"}
    )
    if choice:
        assert facts == {
            "changes_data": False,
            "changes_api": False,
            "large": False,
            "reason": "Simulated request",
        }
