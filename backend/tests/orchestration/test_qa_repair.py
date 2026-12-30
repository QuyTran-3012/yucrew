"""Kiểm tra vòng sửa QA qua worker bền."""

from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import select, update

from aegisflow.api.blobs import BlobStore
from aegisflow.api.decisions import approval_blockers
from aegisflow.contracts.artifacts import (
    BrowserCriterion,
    BrowserQa,
    BrowserRoute,
    ContextPack,
    Plan,
    Screenshot,
    digest_of,
)
from aegisflow.contracts.entities import ErrorKind
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.design.keys import comparison_key
from aegisflow.design.qa_stage import QaRun
from aegisflow.execution import design_stage, qa_stage
from aegisflow.execution.checks import CheckOutcome
from aegisflow.execution.fake_adapter import FakeAdapter
from aegisflow.execution.system_stages import SystemStages
from aegisflow.orchestration.outputs import adapter_outputs, file_name
from tests.api.test_fake_planning import create_and_drain
from tests.design.test_baselines import png
from tests.orchestration.conftest import REGISTRY, run_jobs
from tests.orchestration.design_stage_support import _passed_run
from tests.orchestration.qa_repair_support import QaWorker, _approve, _waiting_gate


class RepairWorker(QaWorker):
    def __init__(self, system, clone, no_ui=False):
        super().__init__(system, clone)
        self.no_ui = no_ui
        self.fake = FakeAdapter(REGISTRY, tasks={"TASK-001": (), "TASK-002": (), "TASK-003": ()})
        self.inputs = []

    def run(self, stage_input, output_dir, stop):
        self.inputs.append(stage_input)
        result = super().run(stage_input, output_dir, stop)
        if "plan" in adapter_outputs(REGISTRY.stages[stage_input.stage_id], stage_input.workflow):
            path = output_dir / file_name("plan")
            plan = Plan.model_validate_json(path.read_bytes())
            a, b, c = plan.tasks
            assert a.ui is not None and b.ui is not None
            a = a.model_copy(update={"ui": a.ui.model_copy(update={"routes": ("/a",)})})
            b = b.model_copy(update={"ui": b.ui.model_copy(update={"routes": ("/b",)})})
            c = c.model_copy(update={"ui": None, "touches_ui": False, "touches_backend": True})
            tasks = (a, b, c)
            if self.no_ui:
                tasks = tuple(task.model_copy(update={"ui": None, "touches_ui": False}) for task in tasks)
            plan = plan.model_copy(update={"tasks": tasks})
            path.write_text(plan.model_copy(update={"digest": digest_of(plan, {"digest"})}).model_dump_json())
        return result


@pytest.mark.parametrize("case", ("b", "both", "app", "limit", "environment", "no_ui"))
@pytest.mark.parametrize("manager_enabled", (False, True))
def test_failed_screen_repairs_from_its_owner(
    client,
    signed_in,
    member_project,
    bind_repository,
    engine,
    tmp_path,
    monkeypatch,
    case,
    request,
    manager_enabled,
):
    if not manager_enabled:
        request.getfixturevalue("manager_fix_off")
    project = member_project("qa-repair")
    bind_repository(project)
    store = BlobStore(tmp_path / "store")
    monkeypatch.setattr(design_stage, "build_pack", lambda *args: ContextPack.model_construct())
    monkeypatch.setattr(design_stage, "load_ui", lambda *args: object())
    monkeypatch.setattr(design_stage, "prototype_commit", lambda *args, **kwargs: ("c" * 40, None))
    monkeypatch.setattr(
        qa_stage,
        "stage_environment",
        lambda *args, **kwargs: (object(), object(), ContextPack.model_construct(), object(), object()),
    )
    monkeypatch.setattr(
        qa_stage,
        "load_candidate",
        lambda *args, **kwargs: SimpleNamespace(head_sha=kwargs["stage_input"].head_sha),
    )

    def design_check(**kwargs):
        run = _passed_run(png())
        return type(run)(
            outcome=run.outcome.model_copy(update={"head_sha": kwargs["commit_sha"]}),
            check=run.check,
            images=run.images,
            environment=run.environment,
        )

    reports = []
    baselines = []
    key = comparison_key("/b", "default", "1440x900", "en", "light", "v1")
    key_a = comparison_key("/a", "default", "1440x900", "en", "light", "v1")

    def browser_qa(**kwargs):
        baselines.append(kwargs["baseline"].digest)
        if case == "environment" and len(baselines) == 1:
            return QaRun(
                CheckOutcome(
                    outputs={}, head_sha=None, error_kind=ErrorKind.ENVIRONMENT_MISSING, detail="missing"
                ),
                None,
            )
        failed = (not reports and case != "environment") or case == "limit"
        keys = (key, key_a) if case == "both" else (key_a,) if reports else (key,)
        criteria = tuple(
            BrowserCriterion(id="visit:" + item, result="fail", note="not_ready") for item in keys
        )
        if case in ("app", "no_ui") and not reports:
            criteria = (BrowserCriterion(id="app", result="fail", note="app"),)
        report = BrowserQa(
            baseline_digest=kwargs["baseline"].digest,
            routes=(
                BrowserRoute(
                    url=key,
                    console_errors=(),
                    request_errors=(),
                    axe=(),
                    screenshot=Screenshot(comparison_key=key, path="qa.png", sha256="a" * 64),
                ),
            ),
            visual_diff=(),
            criteria=criteria if failed else (),
            passed=not failed,
        )
        reports.append(report)
        return QaRun(
            CheckOutcome(
                outputs={"browser_qa.json": report.model_dump_json().encode(), "screenshots": b"shots"},
                head_sha=kwargs["candidate_sha"],
                error_kind=None,
                detail=None,
            ),
            report,
        )

    system = SystemStages(
        engine,
        store,
        cast(Any, SimpleNamespace(github="simulated", dependencies="off", browser_tools=lambda: object())),
        root=tmp_path,
        docker=cast(Any, SimpleNamespace(install_id="qa-worker")),
        design_check=design_check,
        browser_qa=browser_qa,
        registry=REGISTRY,
        context_config=cast(Any, SimpleNamespace(digest="d" * 64)),
    )
    adapter = RepairWorker(system, tmp_path, no_ui=case == "no_ui")
    request = create_and_drain(
        client, signed_in, engine, store, project, workflow="feature", touches_ui=True, drain=False
    )
    run_jobs(engine, store, adapter)
    _approve(client, signed_in, project, request.id, _waiting_gate(engine, request.id))
    run_jobs(engine, store, adapter)
    _approve(client, signed_in, project, request.id, _waiting_gate(engine, request.id))
    run_jobs(engine, store, adapter)
    manager_case = None
    if case == "environment":
        with engine.connect() as conn:
            blocked = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
            if manager_enabled:
                assert blocked.blocked_reason == "manager_fixing"
                manager_case = conn.execute(
                    select(t.manager_case).where(t.manager_case.c.request_id == request.id)
                ).one()
                assert manager_case.blocked_reason == "environment_missing"
            else:
                assert blocked.blocked_reason == "environment_missing"
            assert (
                conn.scalar(select(t.retry_grant.c.id).where(t.retry_grant.c.request_id == request.id))
                is None
            )
        response = client.post(
            f"/api/v1/projects/{project}/requests/{request.id}/retry",
            json={"revision": blocked.revision},
            headers=signed_in
            | {"Idempotency-Key": "retry-environment", "If-Match": etag_of(request.id, blocked.revision)},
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
    implement = next(
        k for k, v in REGISTRY.stages.items() if {o.name for o in v.outputs} >= {"diff", "handoff"}
    )
    assert adapter.fake.calls[(implement, "TASK-001")] == (2 if case in ("both", "app") else 1)
    assert adapter.fake.calls[(implement, "TASK-002")] == (1 if case in ("environment", "no_ui") else 2)
    assert adapter.fake.calls[(implement, "TASK-003")] == (1 if case in ("environment", "no_ui") else 2)
    assert len(baselines) == (1 if case == "no_ui" else 2)
    if case != "no_ui":
        assert baselines[0] == baselines[1]
    with engine.connect() as conn:
        row = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
        if case == "limit":
            if manager_enabled:
                assert row.status == "blocked" and row.blocked_reason == "manager_fixing"
            else:
                assert row.status == "failed" and row.blocked_reason == "retry_limit"
        if case == "no_ui":
            if manager_enabled:
                assert row.status == "blocked" and row.blocked_reason == "manager_fixing"
                assert (
                    conn.scalar(
                        select(t.manager_case.c.blocked_reason).where(
                            t.manager_case.c.request_id == request.id
                        )
                    )
                    == "qa_fail"
                )
            else:
                assert row.status == "blocked" and row.blocked_reason == "qa_fail"
            assert (
                conn.scalar(select(t.retry_grant.c.id).where(t.retry_grant.c.request_id == request.id))
                is None
            )
        assert (
            conn.scalar(
                select(t.approval.c.active).where(
                    t.approval.c.request_id == request.id, t.approval.c.gate == "design"
                )
            )
            is True
        )
        assert (
            len(conn.execute(select(t.ui_baseline).where(t.ui_baseline.c.request_id == request.id)).all())
            == 1
        )

    if case == "b":

        def outputs_of(item):
            return {output.name for output in REGISTRY.stages[item.stage_id].outputs}

        qa_positions = [i for i, item in enumerate(adapter.inputs) if "browser_qa" in outputs_of(item)]
        between = adapter.inputs[qa_positions[0] + 1 : qa_positions[1]]
        verifies = [item for item in between if "verify" in outputs_of(item)]
        assert [item.task_key for item in verifies] == ["TASK-002", "TASK-003", None]
        tail = adapter.inputs[qa_positions[1] :]
        qa_index = next(i for i, item in enumerate(tail) if "browser_qa" in outputs_of(item))
        security_index = next(i for i, item in enumerate(tail) if "security" in outputs_of(item))
        review_index = next(i for i, item in enumerate(tail) if "review" in outputs_of(item))
        assert qa_index < security_index < review_index
        new_head = tail[qa_index].head_sha
        assert new_head != adapter.inputs[qa_positions[0]].head_sha
        assert (
            verifies[-1].head_sha == tail[security_index].head_sha == tail[review_index].head_sha == new_head
        )
        with engine.connect() as conn:
            transaction = conn.begin()
            current = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
            gate = conn.execute(
                select(t.gate).where(t.gate.c.request_id == request.id, t.gate.c.kind == "pr")
            ).one()
            conn.execute(
                update(t.artifact)
                .where(
                    t.artifact.c.request_id == request.id,
                    t.artifact.c.kind == "browser_qa",
                    t.artifact.c.head_sha == new_head,
                )
                .values(head_sha=adapter.inputs[qa_positions[0]].head_sha)
            )
            assert "browser_qa_required" in approval_blockers(conn, current, gate, cast(Any, system.settings))
            transaction.rollback()

    if case == "limit":
        if manager_enabled:
            with engine.connect() as conn:
                manager_case = conn.execute(
                    select(t.manager_case).where(t.manager_case.c.request_id == request.id)
                ).one()
                assert manager_case.blocked_reason == "retry_limit"
        response = client.post(
            f"/api/v1/projects/{project}/requests/{request.id}/retry",
            json={"revision": row.revision},
            headers=signed_in
            | {"Idempotency-Key": "retry-qa-limit", "If-Match": etag_of(request.id, row.revision)},
        )
        assert response.status_code == 200
        if manager_enabled:
            assert manager_case is not None
            with engine.connect() as conn:
                assert (
                    conn.scalar(select(t.manager_case.c.state).where(t.manager_case.c.id == manager_case.id))
                    == "stopped"
                )
        replay = client.post(
            f"/api/v1/projects/{project}/requests/{request.id}/retry",
            json={"revision": row.revision},
            headers=signed_in
            | {"Idempotency-Key": "retry-qa-limit", "If-Match": etag_of(request.id, row.revision)},
        )
        assert replay.status_code == 200 and replay.json() == response.json()
        stale = client.post(
            f"/api/v1/projects/{project}/requests/{request.id}/retry",
            json={"revision": row.revision},
            headers=signed_in
            | {"Idempotency-Key": "retry-qa-stale", "If-Match": etag_of(request.id, row.revision)},
        )
        assert stale.status_code == 412
        with engine.connect() as conn:
            current_revision = conn.scalar(select(t.request.c.revision).where(t.request.c.id == request.id))
            assert response.json()["value"]["revision"] == current_revision
            grants = conn.execute(
                select(t.retry_grant).where(
                    t.retry_grant.c.request_id == request.id, t.retry_grant.c.cause == "owner"
                )
            ).all()
            assert len(grants) == 1
            last_qa = conn.execute(
                select(t.stage_run)
                .where(
                    t.stage_run.c.request_id == request.id,
                    t.stage_run.c.step_index == row.cursor,
                    t.stage_run.c.status == "failed",
                )
                .order_by(t.stage_run.c.run_no.desc())
                .limit(1)
            ).one()
            assert grants[0].logical_job == last_qa.id
            queued = conn.execute(select(t.stage_run).where(t.stage_run.c.id == grants[0].stage_run_id)).one()
            assert queued.status == "queued" and queued.stage_id == implement
            assert conn.scalar(select(t.task.c.key).where(t.task.c.id == queued.task_id)) == "TASK-001"
        run_jobs(engine, store, adapter)
        assert adapter.fake.calls[(implement, "TASK-002")] == 3
        assert adapter.fake.calls[(implement, "TASK-001")] == 2
        repaired = [
            item for item in adapter.inputs if item.stage_id == implement and item.task_key == "TASK-001"
        ][-1]
        assert "browser_qa" in repaired.feedback
        with engine.connect() as conn:
            assert repaired.feedback["browser_qa"].id == conn.scalar(
                select(t.artifact.c.id).where(
                    t.artifact.c.stage_run_id == last_qa.id, t.artifact.c.kind == "browser_qa"
                )
            )
        with engine.connect() as conn:
            again = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
            if manager_enabled:
                assert again.status == "blocked" and again.blocked_reason == "manager_fixing"
            else:
                assert again.status == "failed" and again.blocked_reason == "retry_limit"
            assert again.extra_attempts == row.extra_attempts
        response = client.post(
            f"/api/v1/projects/{project}/requests/{request.id}/retry",
            json={"revision": again.revision},
            headers=signed_in
            | {"Idempotency-Key": "retry-qa-again", "If-Match": etag_of(request.id, again.revision)},
        )
        assert response.status_code == 200
        run_jobs(engine, store, adapter)
        assert adapter.fake.calls[(implement, "TASK-001")] == 3
        with engine.connect() as conn:
            final = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
            if manager_enabled:
                assert final.status == "blocked" and final.blocked_reason == "manager_fixing"
            else:
                assert final.status == "failed" and final.blocked_reason == "retry_limit"
            assert final.extra_attempts == row.extra_attempts
            grants = conn.execute(
                select(t.retry_grant).where(
                    t.retry_grant.c.request_id == request.id, t.retry_grant.c.cause == "owner"
                )
            ).all()
            assert len(grants) == 2 and grants[0].logical_job != grants[1].logical_job


@pytest.mark.parametrize("kind", ("verify", "review"))
@pytest.mark.parametrize("manager_enabled", (False, True))
def test_owner_retry_routes_request_report_to_implement(
    client, signed_in, member_project, bind_repository, engine, tmp_path, kind, request, manager_enabled
):
    import json

    if not manager_enabled:
        request.getfixturevalue("manager_fix_off")
    project = member_project("owner-report")
    bind_repository(project)
    store = BlobStore(tmp_path / "store")
    verify_stage = next(k for k, v in REGISTRY.stages.items() if "verify" in {o.name for o in v.outputs})
    review_stage = next(k for k, v in REGISTRY.stages.items() if "review" in {o.name for o in v.outputs})
    implement = next(
        k for k, v in REGISTRY.stages.items() if {o.name for o in v.outputs} >= {"diff", "handoff"}
    )

    class Reports(FakeAdapter):
        def __init__(self):
            super().__init__(
                REGISTRY,
                script={(review_stage, None, i): "report" for i in (1, 2)} if kind == "review" else {},
            )
            self.inputs = []

        def run(self, stage_input, output_dir, stop):
            self.inputs.append(stage_input)
            result = super().run(stage_input, output_dir, stop)
            if kind == "verify" and stage_input.stage_id == verify_stage and stage_input.task_key is None:
                path = output_dir / file_name("verify")
                value = json.loads(path.read_bytes())
                value["passed"] = False
                value["commands"][0]["exit_code"] = 1
                value["suites"][0].update(
                    passed=0, failed=1, test_ids=["README.md::bad"], failed_ids=["README.md::bad"]
                )
                path.write_text(json.dumps(value))
            return result

    adapter = Reports()
    row = create_and_drain(client, signed_in, engine, store, project, workflow="feature", drain=False)
    run_jobs(engine, store, adapter)
    _approve(client, signed_in, project, row.id, _waiting_gate(engine, row.id))
    with engine.begin() as conn:
        conn.execute(update(t.request).where(t.request.c.id == row.id).values(extra_attempts=4))
    run_jobs(engine, store, adapter)
    manager_case = None
    with engine.connect() as conn:
        failed = conn.execute(select(t.request).where(t.request.c.id == row.id)).one()
        if manager_enabled:
            assert failed.status == "blocked" and failed.blocked_reason == "manager_fixing"
            manager_case = conn.execute(
                select(t.manager_case).where(t.manager_case.c.request_id == row.id)
            ).one()
            assert manager_case.blocked_reason == "retry_limit"
        else:
            assert failed.status == "failed" and failed.blocked_reason == "retry_limit"
    before = adapter.calls[(implement, "TASK-001")]
    response = client.post(
        f"/api/v1/projects/{project}/requests/{row.id}/retry",
        json={"revision": failed.revision},
        headers=signed_in
        | {"Idempotency-Key": "owner-report-retry", "If-Match": etag_of(row.id, failed.revision)},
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
    assert adapter.calls[(implement, "TASK-001")] == before + 1
    repaired = [item for item in adapter.inputs if item.stage_id == implement][-1]
    assert kind in repaired.feedback
    with engine.connect() as conn:
        again = conn.execute(select(t.request).where(t.request.c.id == row.id)).one()
        if manager_enabled:
            assert again.status == "blocked" and again.blocked_reason == "manager_fixing"
        else:
            assert again.status == "failed" and again.blocked_reason == "retry_limit"
        assert again.extra_attempts == 4


def test_owner_retry_after_an_environment_error_runs_only_that_step(
    client, signed_in, member_project, bind_repository, engine, tmp_path
):
    project = member_project("owner-environment")
    bind_repository(project)
    store = BlobStore(tmp_path / "store")
    verify_stage = next(k for k, v in REGISTRY.stages.items() if "verify" in {o.name for o in v.outputs})
    implement = next(
        k for k, v in REGISTRY.stages.items() if {o.name for o in v.outputs} >= {"diff", "handoff"}
    )
    adapter = FakeAdapter(REGISTRY, script={(verify_stage, None, 1): ErrorKind.ENVIRONMENT_MISSING})
    row = create_and_drain(client, signed_in, engine, store, project, workflow="feature", drain=False)
    run_jobs(engine, store, adapter)
    _approve(client, signed_in, project, row.id, _waiting_gate(engine, row.id))
    run_jobs(engine, store, adapter)
    with engine.connect() as conn:
        stopped = conn.execute(select(t.request).where(t.request.c.id == row.id)).one()
    assert stopped.status in ("blocked", "failed")
    before = adapter.calls[(implement, "TASK-001")]
    assert adapter.calls[(verify_stage, None)] == 1
    response = client.post(
        f"/api/v1/projects/{project}/requests/{row.id}/retry",
        json={"revision": stopped.revision},
        headers=signed_in
        | {"Idempotency-Key": "owner-environment", "If-Match": etag_of(row.id, stopped.revision)},
    )
    assert response.status_code == 200
    run_jobs(engine, store, adapter)
    assert adapter.calls[(implement, "TASK-001")] == before
    assert adapter.calls[(verify_stage, None)] == 2
