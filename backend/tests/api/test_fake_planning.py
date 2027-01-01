import subprocess
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select, update

from aegisflow.api.blobs import BlobStore
from aegisflow.contracts.artifacts import Acceptance, Plan, parse_artifact, validate_plan
from aegisflow.db.engine import etag_of
from aegisflow.db.tables import (
    artifact,
    attempt,
    event,
    gate,
    outbox,
    plan,
    request,
    stage_run,
    task,
    usage_record,
)
from aegisflow.events import enqueue
from aegisflow.execution import fake


def create_and_drain(
    client,
    signed_in,
    engine,
    store,
    project_id,
    *,
    workflow="small-change",
    touches_ui=False,
    title="Simulate a plan",
    draft=False,
    drain=True,
    design_choice="auto",
):
    response = client.post(
        f"/api/v1/projects/{project_id}/requests",
        json={
            "title": title,
            "workflow": workflow,
            "touchesUi": touches_ui,
            "draft": draft,
            "designChoice": design_choice,
        },
        headers=signed_in | {"Idempotency-Key": uuid.uuid4().hex},
    )
    assert response.status_code == 201, response.text
    if drain:
        assert fake.drain(engine, store) == (
            0
            if draft
            else len(fake._registry().workflows[workflow].planning)
            - 1
            - int(
                "system_design" in fake._registry().workflows[workflow].planning and design_choice != "always"
            )
            - int("system_design_review" in fake._registry().workflows[workflow].planning)
        )
    with engine.connect() as conn:
        return conn.execute(
            select(request).where(request.c.project_id == project_id).order_by(request.c.key.desc())
        ).first()


@pytest.mark.parametrize(
    ("workflow", "touches_ui", "design_choice"),
    [
        *(
            (name, name == "ui-feature", "auto")
            for name, item in fake._registry().workflows.items()
            if not item.generated
        ),
        ("feature", True, "auto"),
    ],
)
def test_new_request_reaches_the_plan_gate_with_valid_artifacts(
    workflow,
    touches_ui,
    design_choice,
    client,
    signed_in,
    member_project,
    bind_repository,
    engine,
    tmp_path,
):
    project_id = member_project(f"planning-{workflow}")
    repository = tmp_path / f"repository-{workflow}"
    repository.mkdir()
    (repository / "src").mkdir()
    (repository / "src" / "app.py").write_text("def run():\n    return 'ready'\n")
    git = ["git", "-C", str(repository)]
    subprocess.run([*git, "init", "--quiet", "--initial-branch=main"], check=True)
    subprocess.run([*git, "add", "src/app.py"], check=True)
    subprocess.run(
        [*git, "-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-qm", "base"],
        check=True,
    )
    base_sha = subprocess.run(
        [*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()
    bind_repository(project_id, clone_path=str(repository), remote_sha=base_sha)
    row = create_and_drain(
        client,
        signed_in,
        engine,
        BlobStore(tmp_path),
        project_id,
        workflow=workflow,
        touches_ui=touches_ui,
        design_choice=design_choice,
    )
    with engine.connect() as conn:
        artifacts = conn.execute(select(artifact).where(artifact.c.project_id == project_id)).all()
        plans = conn.execute(select(plan).where(plan.c.project_id == project_id)).all()
        runs = conn.execute(
            select(stage_run.c.stage_id, stage_run.c.status, stage_run.c.reason)
            .where(stage_run.c.project_id == project_id)
            .order_by(stage_run.c.seq)
        ).all()
        request_state = conn.execute(
            select(request.c.status, request.c.blocked_reason).where(request.c.project_id == project_id)
        ).one()
        assert request_state.status == "waiting_approval", (request_state, runs)
        store = BlobStore(tmp_path)
        acceptance_ref = next(item for item in artifacts if item.kind == "acceptance")
        plan_ref = next(item for item in artifacts if item.kind == "plan")
        with store.open(acceptance_ref.blob_sha256) as handle:
            acceptance = Acceptance.model_validate(parse_artifact("acceptance", handle.read()).model_dump())
        with store.open(plan_ref.blob_sha256) as handle:
            stored_plan = Plan.model_validate(parse_artifact("plan", handle.read()).model_dump())
        stored_gate = conn.execute(select(gate).where(gate.c.project_id == project_id)).one()
        runs = conn.execute(
            select(stage_run).where(stage_run.c.project_id == project_id).order_by(stage_run.c.seq)
        ).all()
        attempts = conn.execute(select(attempt).where(attempt.c.project_id == project_id)).all()
    assert isinstance(acceptance, Acceptance)
    design_ref = next((item for item in artifacts if item.kind == "system_design"), None)
    design = None
    if design_ref:
        with BlobStore(tmp_path).open(design_ref.blob_sha256) as handle:
            from aegisflow.contracts.artifacts import SystemDesign

            design = SystemDesign.model_validate(parse_artifact("system_design", handle.read()).model_dump())
    validate_plan(stored_plan, acceptance, design)
    assert plans[0].digest == stored_gate.digest == stored_plan.digest
    assert all(BlobStore(tmp_path).verify(item.blob_sha256) for item in artifacts)
    assert tuple(item.stage_id for item in runs) == tuple(fake._registry().workflows[workflow].planning)
    if "system_design" in fake._registry().workflows[workflow].planning and design_choice != "always":
        design_run = next(item for item in runs if item.stage_id == "system_design")
        assert (design_run.status, design_run.reason) == (
            "skipped",
            "condition false: request.needs_system_design",
        )
    elif design is not None:
        assert design.scope == "delta"
        assert stored_plan.design_digest is not None
        assert stored_plan.tasks[0].design_refs == ("simulated-choice",)
    artifact_ids = {item.id for item in artifacts}
    assert all(set(item.input_artifact_ids) <= artifact_ids for item in attempts)
    assert all(set(item.output_artifact_ids) <= artifact_ids for item in attempts)
    assert row.status == "waiting_approval"


def test_plan_feedback_creates_the_next_version_and_gate(
    client, signed_in, member_project, bind_repository, engine, tmp_path
):
    project_id = member_project("feedback")
    bind_repository(project_id)
    row = create_and_drain(client, signed_in, engine, BlobStore(tmp_path), project_id)
    with engine.connect() as conn:
        first = conn.execute(select(gate).where(gate.c.project_id == project_id)).one()
    response = client.post(
        f"/api/v1/projects/{project_id}/requests/{row.id}/approvals",
        json={
            "gateRunId": first.gate_run_id,
            "gate": "plan",
            "revision": 1,
            "digest": first.digest,
            "decision": "request_changes",
            "comment": "Please revise the plan.",
        },
        headers=signed_in
        | {"Idempotency-Key": "request-plan-changes", "If-Match": etag_of(first.gate_run_id, 1)},
    )
    assert response.status_code == 200
    assert fake.drain(engine, BlobStore(tmp_path)) == 1
    with engine.connect() as conn:
        plans = conn.execute(
            select(plan).where(plan.c.project_id == project_id).order_by(plan.c.version)
        ).all()
        gates = conn.execute(
            select(gate).where(gate.c.project_id == project_id).order_by(gate.c.gate_run_id)
        ).all()
        tasks = conn.execute(select(task).where(task.c.project_id == project_id)).all()
    assert [item.version for item in plans] == [1, 2]
    assert len(tasks) == 1 and tasks[0].key == "TASK-001"
    second = next(item for item in gates if item.target_revision == 2)
    stale = client.post(
        f"/api/v1/projects/{project_id}/requests/{row.id}/approvals",
        json={
            "gateRunId": first.gate_run_id,
            "gate": "plan",
            "revision": 1,
            "digest": first.digest,
            "decision": "approve",
        },
        headers=signed_in
        | {"Idempotency-Key": "approve-old-plan", "If-Match": etag_of(first.gate_run_id, 2)},
    )
    assert stale.status_code == 412
    approved = client.post(
        f"/api/v1/projects/{project_id}/requests/{row.id}/approvals",
        json={
            "gateRunId": second.gate_run_id,
            "gate": "plan",
            "revision": 1,
            "digest": second.digest,
            "decision": "approve",
        },
        headers=signed_in
        | {"Idempotency-Key": "approve-new-plan", "If-Match": etag_of(second.gate_run_id, 1)},
    )
    assert approved.status_code == 200


def test_two_drains_do_not_plan_twice(client, signed_in, member_project, bind_repository, engine, tmp_path):
    project_id = member_project("planning-race")
    bind_repository(project_id)
    for number in range(10):
        create_and_drain(
            client, signed_in, engine, BlobStore(tmp_path), project_id, title=f"Plan {number}", drain=False
        )
    barrier = threading.Barrier(2)

    def drain():
        barrier.wait(timeout=10)
        return fake.drain(engine, BlobStore(tmp_path))

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(lambda _: drain(), range(2))) == 10 * (
            len(fake._registry().workflows["small-change"].planning) - 1
        )
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(plan)) == 10
        assert conn.scalar(select(func.count()).select_from(gate)) == 10
        assert conn.scalar(select(func.count()).select_from(task)) == 10
        assert (
            conn.scalars(select(task.c.key).where(task.c.project_id == project_id).order_by(task.c.key)).all()
            == ["TASK-001"] * 10
        )


def test_cancelled_request_is_not_planned(
    client, signed_in, member_project, bind_repository, engine, tmp_path
):
    project_id = member_project("cancel-planning")
    bind_repository(project_id)
    row = create_and_drain(client, signed_in, engine, BlobStore(tmp_path), project_id, drain=False)
    response = client.post(
        f"/api/v1/projects/{project_id}/requests/{row.id}/cancel",
        json={"revision": 1},
        headers=signed_in | {"Idempotency-Key": "cancel-planning", "If-Match": etag_of(row.id, 1)},
    )
    assert response.status_code == 200
    assert fake.drain(engine, BlobStore(tmp_path)) == 0
    with engine.connect() as conn:
        assert conn.scalar(select(request.c.status).where(request.c.id == row.id)) == "cancelled"
        item = conn.execute(
            select(outbox).where(
                outbox.c.payload["request_id"].astext == row.id, outbox.c.topic == "request.submitted"
            )
        ).one()
        assert item.done_at is not None
        assert conn.scalar(select(func.count()).select_from(stage_run)) == 0


def test_paused_request_is_left_queued(client, signed_in, member_project, bind_repository, engine, tmp_path):
    project_id = member_project("pause-planning")
    bind_repository(project_id)
    row = create_and_drain(client, signed_in, engine, BlobStore(tmp_path), project_id, drain=False)
    response = client.post(
        f"/api/v1/projects/{project_id}/requests/{row.id}/pause",
        json={"revision": 1},
        headers=signed_in | {"Idempotency-Key": "pause-planning", "If-Match": etag_of(row.id, 1)},
    )
    assert response.status_code == 200
    assert fake.drain(engine, BlobStore(tmp_path)) == 0
    with engine.connect() as conn:
        paused = conn.execute(select(request).where(request.c.id == row.id)).one()
        assert (
            conn.scalar(select(outbox.c.done_at).where(outbox.c.payload["request_id"].astext == row.id))
            is None
        )
    response = client.post(
        f"/api/v1/projects/{project_id}/requests/{row.id}/resume",
        json={"revision": paused.revision},
        headers=signed_in
        | {"Idempotency-Key": "resume-planning", "If-Match": etag_of(row.id, paused.revision)},
    )
    assert response.status_code == 200
    assert fake.drain(engine, BlobStore(tmp_path)) == 2


def test_worker_consumes_recognized_topics(
    client, signed_in, member_project, bind_repository, engine, tmp_path
):
    project_id = member_project("k04-topics")
    bind_repository(project_id)
    row = create_and_drain(client, signed_in, engine, BlobStore(tmp_path), project_id, drain=False)
    with engine.begin() as conn:
        conn.execute(
            update(outbox)
            .where(outbox.c.payload["request_id"].astext == row.id)
            .values(done_at=datetime.now(UTC))
        )
        for topic, key, payload in (
            ("request.paused", "paused", {"request_id": row.id}),
            ("request.cancelled", "cancelled", {"request_id": row.id}),
            ("task.unknown", "unknown", {"request_id": row.id}),
            ("request.advance", "design", {"request_id": row.id, "gate": "design"}),
            ("request.advance", "pr", {"request_id": row.id, "gate": "pr"}),
        ):
            enqueue(conn, project_id, topic, f"{topic}:{key}:{row.id}", payload)
    assert fake.drain(engine, BlobStore(tmp_path)) == 2
    with engine.connect() as conn:
        pending = conn.scalars(select(outbox.c.topic).where(outbox.c.done_at.is_(None))).all()
        assert pending == ["task.unknown"]


def test_usage_of_fake_attempts_is_explicitly_simulated(
    client, signed_in, member_project, bind_repository, engine, tmp_path
):
    project_id = member_project("usage")
    bind_repository(project_id)
    create_and_drain(client, signed_in, engine, BlobStore(tmp_path), project_id)
    with engine.connect() as conn:
        attempts = conn.execute(select(attempt).where(attempt.c.project_id == project_id)).all()
        records = conn.execute(select(usage_record).where(usage_record.c.project_id == project_id)).all()
        expected = sum(
            fake._registry().stages[s].kind == "llm"
            for s in fake._registry().workflows["small-change"].planning
        )
        assert len(records) == expected
        assert all(row.payload["provider"] == "simulated" for row in records)
        assert all(row.payload["input_total"] == 100 and row.payload["output_total"] == 16 for row in records)
        assert all(row.payload["attempt_id"] == row.attempt_id for row in records)
    assert all(item.cli is None and item.model is None for item in attempts)
    assert all(item.reserved_tokens is None and item.pending_tokens is None for item in attempts)


def test_draft_is_planned_after_resume(client, signed_in, member_project, bind_repository, engine, tmp_path):
    project_id = member_project("draft")
    bind_repository(project_id)
    row = create_and_drain(client, signed_in, engine, BlobStore(tmp_path), project_id, draft=True)
    assert fake.drain(engine, BlobStore(tmp_path)) == 0
    response = client.post(
        f"/api/v1/projects/{project_id}/requests/{row.id}/resume",
        json={"revision": 1},
        headers=signed_in | {"Idempotency-Key": "resume-draft", "If-Match": etag_of(row.id, 1)},
    )
    assert response.status_code == 200
    assert fake.drain(engine, BlobStore(tmp_path)) == 2


def test_title_with_a_secret_never_reaches_artifacts_events_or_a_gate(
    client, signed_in, member_project, bind_repository, engine, tmp_path
):
    project_id = member_project("secret-title")
    bind_repository(project_id)
    secret = "a" * 16
    create_and_drain(
        client,
        signed_in,
        engine,
        BlobStore(tmp_path),
        project_id,
        title="api" + "_key = '" + secret + "'",
        drain=False,
    )
    fake.drain(engine, BlobStore(tmp_path))
    with engine.connect() as conn:
        assert "artifact_invalid" in conn.scalars(select(attempt.c.error_kind)).all()
        for table in (artifact, event, outbox, stage_run, attempt, task, plan):
            assert all(secret not in str(row) for row in conn.execute(select(table)))
        assert conn.scalar(select(func.count()).select_from(gate)) == 0
    holding = [
        file for file in tmp_path.rglob("*") if file.is_file() and secret.encode() in file.read_bytes()
    ]
    assert holding and all("quarantine" in file.relative_to(tmp_path).parts for file in holding)


def test_task_estimate_comes_from_the_registry(
    client, signed_in, member_project, bind_repository, engine, tmp_path
):
    project_id = member_project("estimate")
    bind_repository(project_id)
    create_and_drain(client, signed_in, engine, BlobStore(tmp_path), project_id)
    registry = fake._registry()
    expected = sum(
        budget.max_tokens or 0
        for stage_id in registry.workflows["small-change"].per_task
        if (budget := registry.stages[stage_id].budget) is not None
    )
    with engine.connect() as conn:
        assert conn.scalar(select(task.c.token_estimate).where(task.c.project_id == project_id)) == expected


def test_owner_sees_unreviewed_design_state(
    client, signed_in, member_project, bind_repository, engine, tmp_path
):
    project_id = member_project("review-state")
    bind_repository(project_id)
    row = create_and_drain(
        client, signed_in, engine, BlobStore(tmp_path), project_id, workflow="feature", drain=False
    )
    with engine.begin() as conn:
        conn.execute(
            update(request)
            .where(request.c.id == row.id)
            .values(design_scope="full", design_review_state="unreviewed")
        )
    from sqlalchemy import event as sqlalchemy_event

    queries = []

    def record_query(conn, cursor, statement, parameters, context, executemany):
        if "FROM artifact" in statement:
            queries.append(statement)

    sqlalchemy_event.listen(engine, "before_cursor_execute", record_query)
    try:
        response = client.get(f"/api/v1/projects/{project_id}/requests/{row.id}", headers=signed_in)
    finally:
        sqlalchemy_event.remove(engine, "before_cursor_execute", record_query)
    assert response.status_code == 200
    assert response.json()["request"]["designReview"]["state"] == "unreviewed"
    assert sum("artifact.kind IN" in query for query in queries) == 1
