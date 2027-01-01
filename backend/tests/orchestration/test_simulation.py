import uuid

import pytest
from sqlalchemy import select

from aegisflow.api.blobs import BlobStore
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.execution.fake_adapter import FakeAdapter
from aegisflow.orchestration.simulation import read_trace
from tests.api.test_fake_planning import create_and_drain
from tests.orchestration.conftest import REGISTRY, run_jobs


def simulate_to_pr(
    client,
    signed_in,
    member_project,
    bind_repository,
    engine,
    tmp_path,
    workflow,
    ui,
    adapter=None,
    *,
    legacy_design_choice=False,
):
    project = member_project("simulation-" + uuid.uuid4().hex)
    bind_repository(project)
    store = BlobStore(tmp_path / project)
    request = create_and_drain(
        client, signed_in, engine, store, project, workflow=workflow, touches_ui=ui, drain=False
    )
    if legacy_design_choice:
        with engine.begin() as conn:
            conn.execute(t.request.update().where(t.request.c.id == request.id).values(design_choice=None))
    for _ in range(5):
        run_jobs(engine, store, adapter)
        with engine.connect() as conn:
            row = conn.execute(
                select(t.request).where(t.request.c.project_id == project, t.request.c.id == request.id)
            ).one()
            gate = conn.execute(
                select(t.gate)
                .join(
                    t.stage_run,
                    (t.stage_run.c.project_id == t.gate.c.project_id)
                    & (t.stage_run.c.id == t.gate.c.gate_run_id),
                )
                .where(
                    t.gate.c.project_id == project,
                    t.gate.c.request_id == request.id,
                    t.gate.c.closed_at.is_(None),
                    t.stage_run.c.status == "waiting_approval",
                )
            ).first()
            if row.status == "pr_open":
                return read_trace(conn, project, request.id)
        assert gate is not None
        response = client.post(
            f"/api/v1/projects/{project}/requests/{request.id}/approvals",
            json={
                "gateRunId": gate.gate_run_id,
                "gate": gate.kind,
                "revision": gate.revision,
                "digest": gate.digest,
                "decision": "approve",
            },
            headers=signed_in
            | {"Idempotency-Key": uuid.uuid4().hex, "If-Match": etag_of(gate.gate_run_id, gate.revision)},
        )
        assert response.status_code == 200
    raise AssertionError("PR gate not reached")


def test_equal_small_change_traces(client, signed_in, member_project, bind_repository, engine, tmp_path):
    first = simulate_to_pr(
        client, signed_in, member_project, bind_repository, engine, tmp_path, "small-change", False
    )
    second = simulate_to_pr(
        client, signed_in, member_project, bind_repository, engine, tmp_path, "small-change", False
    )
    assert first.steps
    assert first == second


@pytest.mark.parametrize(
    ("workflow", "ui"),
    [
        ("small-change", False),
        ("small-change", True),
        ("feature", False),
        ("feature", True),
        ("bugfix", False),
        ("bugfix", True),
        ("refactor", False),
        ("refactor", True),
        ("ui-feature", True),
    ],
)
def test_workflows_reach_pr(
    workflow, ui, client, signed_in, member_project, bind_repository, engine, tmp_path
):
    trace = simulate_to_pr(client, signed_in, member_project, bind_repository, engine, tmp_path, workflow, ui)
    expected_by_case = {
        ("small-change", False): [
            ("context_pack", None),
            ("plan", None),
            ("gate_plan", None),
            ("implement", "TASK-001"),
            ("verify", "TASK-001"),
            ("verify", None),
            ("browser_qa", None),
            ("security", None),
            ("review", None),
            ("open_pr", None),
            ("gate_pr", None),
        ],
        ("small-change", True): [
            ("context_pack", None),
            ("plan", None),
            ("gate_plan", None),
            ("ui_design", None),
            ("ui_prototype", None),
            ("design_check", None),
            ("gate_design", None),
            ("implement", "TASK-001"),
            ("verify", "TASK-001"),
            ("verify", None),
            ("browser_qa", None),
            ("security", None),
            ("review", None),
            ("open_pr", None),
            ("gate_pr", None),
        ],
        ("feature", False): [
            ("context_pack", None),
            ("intake", None),
            ("system_design", None),
            ("system_design_review", None),
            ("plan", None),
            ("gate_plan", None),
            ("implement", "TASK-001"),
            ("verify", "TASK-001"),
            ("verify", None),
            ("browser_qa", None),
            ("security", None),
            ("review", None),
            ("open_pr", None),
            ("gate_pr", None),
        ],
        ("feature", True): [
            ("context_pack", None),
            ("intake", None),
            ("system_design", None),
            ("system_design_review", None),
            ("plan", None),
            ("gate_plan", None),
            ("ui_design", None),
            ("ui_prototype", None),
            ("design_check", None),
            ("gate_design", None),
            ("implement", "TASK-001"),
            ("verify", "TASK-001"),
            ("verify", None),
            ("browser_qa", None),
            ("security", None),
            ("review", None),
            ("open_pr", None),
            ("gate_pr", None),
        ],
        ("bugfix", False): [
            ("context_pack", None),
            ("intake", None),
            ("plan", None),
            ("gate_plan", None),
            ("reproduce", "TASK-001"),
            ("ui_design", None),
            ("ui_prototype", None),
            ("design_check", None),
            ("gate_design", None),
            ("implement", "TASK-001"),
            ("verify", "TASK-001"),
            ("verify", None),
            ("browser_qa", None),
            ("security", None),
            ("review", None),
            ("open_pr", None),
            ("gate_pr", None),
        ],
        ("bugfix", True): [
            ("context_pack", None),
            ("intake", None),
            ("plan", None),
            ("gate_plan", None),
            ("reproduce", "TASK-001"),
            ("ui_design", None),
            ("ui_prototype", None),
            ("design_check", None),
            ("gate_design", None),
            ("implement", "TASK-001"),
            ("verify", "TASK-001"),
            ("verify", None),
            ("browser_qa", None),
            ("security", None),
            ("review", None),
            ("open_pr", None),
            ("gate_pr", None),
        ],
        ("refactor", False): [
            ("context_pack", None),
            ("intake", None),
            ("system_design", None),
            ("system_design_review", None),
            ("plan", None),
            ("gate_plan", None),
            ("implement", "TASK-001"),
            ("verify", "TASK-001"),
            ("verify", None),
            ("browser_qa", None),
            ("security", None),
            ("review", None),
            ("open_pr", None),
            ("gate_pr", None),
        ],
        ("refactor", True): [
            ("context_pack", None),
            ("intake", None),
            ("system_design", None),
            ("system_design_review", None),
            ("plan", None),
            ("gate_plan", None),
            ("implement", "TASK-001"),
            ("verify", "TASK-001"),
            ("verify", None),
            ("browser_qa", None),
            ("security", None),
            ("review", None),
            ("open_pr", None),
            ("gate_pr", None),
        ],
        ("ui-feature", True): [
            ("context_pack", None),
            ("intake", None),
            ("system_design", None),
            ("system_design_review", None),
            ("plan", None),
            ("gate_plan", None),
            ("ui_design", None),
            ("ui_prototype", None),
            ("design_check", None),
            ("gate_design", None),
            ("implement", "TASK-001"),
            ("verify", "TASK-001"),
            ("verify", None),
            ("browser_qa", None),
            ("security", None),
            ("review", None),
            ("open_pr", None),
            ("gate_pr", None),
        ],
    }
    expected = expected_by_case[(workflow, ui)]
    assert [(s.stage_id, s.task_key) for s in trace.steps] == expected
    if workflow in {"feature", "refactor", "ui-feature"}:
        design_step = next(s for s in trace.steps if s.stage_id == "system_design")
        assert design_step.status == "skipped"
        review_step = next(s for s in trace.steps if s.stage_id == "system_design_review")
        assert review_step.status == "skipped"
    assert next(s for s in trace.steps if s.stage_id == "browser_qa").status == (
        "succeeded" if ui else "skipped"
    )
    available = set()
    for step in trace.steps:
        assert set(step.inputs) <= available
        available.update(step.outputs)
    assert trace.steps[-1].stage_id == "gate_pr"
    assert trace.steps[-1].status == "waiting_approval"
    with engine.connect() as conn:
        from aegisflow.contracts.artifacts import Evidence

        sealed = conn.scalars(select(t.artifact.c.content).where(t.artifact.c.kind == "evidence")).all()
        assert sealed
        for content in sealed:
            evidence = Evidence.model_validate(content)
            assert evidence.criteria and all(row.result == "pass" for row in evidence.criteria)
            assert all(len(row.artifact_ids) >= 2 for row in evidence.criteria)
    assert len({(s.stage_id, s.scope, s.task_key, s.run_no) for s in trace.steps}) == len(trace.steps)


def test_legacy_request_keeps_pre_design_stage_list(
    client, signed_in, member_project, bind_repository, engine, tmp_path
):
    trace = simulate_to_pr(
        client,
        signed_in,
        member_project,
        bind_repository,
        engine,
        tmp_path,
        "feature",
        False,
        legacy_design_choice=True,
    )
    assert [step.stage_id for step in trace.steps] == [
        "context_pack",
        "intake",
        "plan",
        "gate_plan",
        "implement",
        "verify",
        "verify",
        "browser_qa",
        "security",
        "review",
        "open_pr",
        "gate_pr",
    ]


def test_small_change_order_and_input_provenance(
    client, signed_in, member_project, bind_repository, engine, tmp_path
):
    trace = simulate_to_pr(
        client, signed_in, member_project, bind_repository, engine, tmp_path, "small-change", False
    )
    assert [s.stage_id for s in trace.steps] == [
        "context_pack",
        "plan",
        "gate_plan",
        "implement",
        "verify",
        "verify",
        "browser_qa",
        "security",
        "review",
        "open_pr",
        "gate_pr",
    ]
    available = set()
    for step in trace.steps:
        assert set(step.inputs) <= available
        available.update(step.outputs)
    task_verify = next(s for s in trace.steps if s.stage_id == "verify" and s.scope == "task")
    assert "diff#TASK-001" in task_verify.inputs


def test_req_071_small_change_final_checks(
    client, signed_in, member_project, bind_repository, engine, tmp_path
):
    trace = simulate_to_pr(
        client, signed_in, member_project, bind_repository, engine, tmp_path, "small-change", False
    )
    assert not any(s.stage_id == "intake" for s in trace.steps)
    pr = next(i for i, s in enumerate(trace.steps) if s.stage_id == "open_pr")
    for name in ("verify", "security", "review"):
        assert any(
            s.stage_id == name and s.scope == "request" and s.status == "succeeded" for s in trace.steps[:pr]
        )


def test_dependent_tasks_run_in_order(client, signed_in, member_project, bind_repository, engine, tmp_path):
    adapter = FakeAdapter(REGISTRY, tasks={"TASK-001": (), "TASK-002": ("TASK-001",)})
    trace = simulate_to_pr(
        client, signed_in, member_project, bind_repository, engine, tmp_path, "small-change", False, adapter
    )
    pairs = [(s.stage_id, s.task_key) for s in trace.steps]
    assert pairs.index(("verify", "TASK-001")) < pairs.index(("implement", "TASK-002"))
    assert "diff#TASK-001" in next(
        s.outputs for s in trace.steps if (s.stage_id, s.task_key) == ("implement", "TASK-001")
    )
    assert "diff#TASK-002" in next(
        s.outputs for s in trace.steps if (s.stage_id, s.task_key) == ("implement", "TASK-002")
    )


def test_task_does_not_read_another_tasks_outputs(
    client, signed_in, member_project, bind_repository, engine, tmp_path
):
    adapter = FakeAdapter(REGISTRY, tasks={"TASK-001": (), "TASK-002": ()})
    trace = simulate_to_pr(
        client, signed_in, member_project, bind_repository, engine, tmp_path, "small-change", False, adapter
    )
    seen = [(s.task_key, name) for s in trace.steps if s.task_key for name in s.inputs if "#" in name]
    assert {key for key, _ in seen} == {"TASK-001", "TASK-002"}
    assert all(key in name for key, name in seen)


def test_repair_replaces_task_reports(client, signed_in, member_project, bind_repository, engine, tmp_path):
    adapter = FakeAdapter(REGISTRY, script={("verify", "TASK-001", 1): "report"})
    trace = simulate_to_pr(
        client, signed_in, member_project, bind_repository, engine, tmp_path, "small-change", False, adapter
    )
    repair = next(i for i, s in enumerate(trace.steps) if s.stage_id == "implement" and s.run_no == 2)
    assert "verify#TASK-001" in trace.steps[repair].inputs
    later = trace.steps[repair + 1 :]
    assert any("diff#TASK-001@2" in s.inputs for s in later)
    assert any("verify#TASK-001@2" in s.outputs for s in later)
    assert all("diff#TASK-001" not in s.inputs and "verify#TASK-001" not in s.inputs for s in later)


def test_plan_changes_replace_tasks(client, signed_in, member_project, bind_repository, engine, tmp_path):
    project = member_project("plan-changes-" + uuid.uuid4().hex)
    bind_repository(project)
    store = BlobStore(tmp_path / project)
    request = create_and_drain(client, signed_in, engine, store, project, drain=False)
    adapter = FakeAdapter(REGISTRY, tasks={"TASK-001": ()})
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
            "decision": "request_changes",
            "comment": "Revise the plan.",
        },
        headers=signed_in
        | {"Idempotency-Key": uuid.uuid4().hex, "If-Match": etag_of(gate.gate_run_id, gate.revision)},
    )
    assert response.status_code == 200
    adapter.tasks = {"TASK-002": ()}
    for _ in range(5):
        run_jobs(engine, store, adapter)
        with engine.connect() as conn:
            trace = read_trace(conn, project, request.id)
            row = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
            gate = conn.execute(
                select(t.gate)
                .join(
                    t.stage_run,
                    (t.stage_run.c.project_id == t.gate.c.project_id)
                    & (t.stage_run.c.id == t.gate.c.gate_run_id),
                )
                .where(
                    t.gate.c.project_id == project,
                    t.gate.c.closed_at.is_(None),
                    t.stage_run.c.status == "waiting_approval",
                )
            ).first()
        if row.status == "pr_open":
            assert sum(s.stage_id == "gate_plan" for s in trace.steps) == 2
            assert not any(s.task_key == "TASK-001" for s in trace.steps)
            assert any(s.stage_id == "implement" and s.task_key == "TASK-002" for s in trace.steps)
            return
        assert gate is not None
        response = client.post(
            f"/api/v1/projects/{project}/requests/{request.id}/approvals",
            json={
                "gateRunId": gate.gate_run_id,
                "gate": gate.kind,
                "revision": gate.revision,
                "digest": gate.digest,
                "decision": "approve",
            },
            headers=signed_in
            | {"Idempotency-Key": uuid.uuid4().hex, "If-Match": etag_of(gate.gate_run_id, gate.revision)},
        )
        assert response.status_code == 200
    raise AssertionError("PR gate not reached")


def test_interleaved_projects_match_individual_traces(
    client, signed_in, member_project, bind_repository, engine, tmp_path
):
    from sqlalchemy import text

    from aegisflow.orchestration.execute import run_stage
    from aegisflow.orchestration.policy import EnginePolicy
    from aegisflow.orchestration.relay import relay

    alone = [
        simulate_to_pr(
            client, signed_in, member_project, bind_repository, engine, tmp_path, "small-change", False
        )
        for _ in range(2)
    ]
    cases = []
    for _ in range(2):
        project = member_project("interleaved-" + uuid.uuid4().hex)
        bind_repository(project)
        store = BlobStore(tmp_path / project)
        request = create_and_drain(client, signed_in, engine, store, project, drain=False)
        cases.append((project, store, request))
    adapter = FakeAdapter(REGISTRY)
    dispatched = []
    for _ in range(100):
        relay(engine, REGISTRY)
        with engine.connect() as conn:
            job = conn.execute(
                text("SELECT id, args FROM procrastinate_jobs WHERE status = 'todo' ORDER BY id LIMIT 1")
            ).first()
        if job is not None:
            project, store, _ = next(case for case in cases if case[0] == job.args["project_id"])
            dispatched.append(project)
            run_stage(
                engine, store, adapter, REGISTRY, EnginePolicy(), project, job.args["run_id"], "test-worker"
            )
            with engine.begin() as conn:
                conn.execute(
                    text("UPDATE procrastinate_jobs SET status = 'succeeded' WHERE id = :id"), {"id": job.id}
                )
            continue
        done = 0
        for project, _store, request in cases:
            with engine.connect() as conn:
                row = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
                gate = conn.execute(
                    select(t.gate)
                    .join(
                        t.stage_run,
                        (t.stage_run.c.project_id == t.gate.c.project_id)
                        & (t.stage_run.c.id == t.gate.c.gate_run_id),
                    )
                    .where(
                        t.gate.c.project_id == project,
                        t.gate.c.closed_at.is_(None),
                        t.stage_run.c.status == "waiting_approval",
                    )
                ).first()
            if row.status == "pr_open":
                done += 1
                continue
            assert gate is not None
            response = client.post(
                f"/api/v1/projects/{project}/requests/{request.id}/approvals",
                json={
                    "gateRunId": gate.gate_run_id,
                    "gate": gate.kind,
                    "revision": gate.revision,
                    "digest": gate.digest,
                    "decision": "approve",
                },
                headers=signed_in
                | {"Idempotency-Key": uuid.uuid4().hex, "If-Match": etag_of(gate.gate_run_id, gate.revision)},
            )
            assert response.status_code == 200
        if done == 2:
            break
    else:
        raise AssertionError("PR gates not reached")
    with engine.connect() as conn:
        traces = [read_trace(conn, project, request.id) for project, _, request in cases]
    assert traces == alone
    assert sum(a != b for a, b in zip(dispatched, dispatched[1:], strict=False)) >= 2
