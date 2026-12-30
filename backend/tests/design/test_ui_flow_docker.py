"""Nghiệm thu luồng UI bằng Git và trình duyệt trong container thật."""

import hashlib
import shutil
import tempfile
import uuid

import pytest
from sqlalchemy import select

from aegisflow.api.blobs import BlobStore
from aegisflow.db import tables as t
from tests.api.conftest import *  # noqa: F403
from tests.api.test_fake_planning import create_and_drain
from tests.design.ui_flow_support import ROOT, UiWorker, make_system, sample_repository
from tests.orchestration.conftest import run_jobs

pytestmark = pytest.mark.skipif(shutil.which("docker") is None, reason="Docker CLI unavailable")


@pytest.fixture
def ui_flow(client, signed_in, member_project, bind_repository, engine, settings, tmp_path, monkeypatch):
    project = member_project("ui-docker-flow")
    clone, base = sample_repository(tmp_path)
    binding = bind_repository(project, clone_path=str(clone), remote_sha=base)
    store = BlobStore(settings.data_dir)
    system = make_system(engine, store, settings, tmp_path, binding, "ui-flow-" + uuid.uuid4().hex)
    assert system.docker is not None
    temporary_root = ROOT / ".tmp"
    temporary_root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ui-flow-", dir=temporary_root) as runtime:
        monkeypatch.setattr(tempfile, "tempdir", runtime)
        try:
            yield project, clone, store, system
        finally:
            for kind in ("container", "network", "volume"):
                assert system.docker.owned(kind) == (), kind


def reports(client, project, request_id, kind):
    url = f"/api/v1/projects/{project}/requests/{request_id}/artifacts"
    rows = []
    while url:
        response = client.get(url)
        assert response.status_code == 200
        page = response.json()
        rows.extend(item["data"] for item in page["items"] if item["data"]["kind"] == kind)
        cursor = page.get("nextCursor")
        url = (
            f"/api/v1/projects/{project}/requests/{request_id}/artifacts?cursor={cursor}" if cursor else None
        )
    result = []
    for row in reversed(rows):
        response = client.get(f"/api/v1/projects/{project}/artifacts/{row['id']}")
        assert response.status_code == 200
        result.append(response.json())
    return result


def waiting_gate(client, project, request_id):
    response = client.get(f"/api/v1/projects/{project}/requests/{request_id}")
    assert response.status_code == 200
    pending = [gate for gate in response.json()["gates"] if gate["state"] == "pending"]
    assert len(pending) == 1
    return pending[0]


def approve(client, signed_in, project, request_id, gate):
    response = client.post(
        f"/api/v1/projects/{project}/requests/{request_id}/approvals",
        json={key: gate[key] for key in ("gateRunId", "gate", "revision", "digest")}
        | {"decision": "approve"},
        headers=signed_in | {"Idempotency-Key": "approve-" + gate["gate"], "If-Match": gate["etag"]},
    )
    assert response.status_code == 200


def reach_design(client, signed_in, engine, ui_flow, *, missing_button=False):
    project, clone, store, system = ui_flow
    worker = UiWorker(system, clone, missing_button=missing_button)
    request = create_and_drain(
        client, signed_in, engine, store, project, workflow="ui-feature", touches_ui=True, drain=False
    )
    run_jobs(engine, store, worker)
    plan = waiting_gate(client, project, request.id)
    assert plan["gate"] == "plan"
    approve(client, signed_in, project, request.id, plan)
    run_jobs(engine, store, worker)
    checks = reports(client, project, request.id, "design_check")
    assert len(checks) == 1 and checks[0]["passed"] is True
    design = waiting_gate(client, project, request.id)
    assert design["gate"] == "design"
    approve(client, signed_in, project, request.id, design)
    return request.id, worker, checks[0]


def test_ui_request_reaches_the_pr_gate(client, signed_in, engine, ui_flow):
    project, _, store, _ = ui_flow
    request_id, worker, check = reach_design(client, signed_in, engine, ui_flow)
    run_jobs(engine, store, worker)
    qa_reports = reports(client, project, request_id, "browser_qa")
    assert len(qa_reports) == 1
    qa = qa_reports[0]
    assert qa["passed"] is True
    assert qa["baseline_digest"] == check["baseline_digest"] is not None
    assert waiting_gate(client, project, request_id)["gate"] == "pr"
    assert worker.implement_runs == 1 and len(worker.qa_inputs) == 1
    shots = (check["screenshots"], [route["screenshot"] for route in qa["routes"]])
    for artifact_shots in shots:
        assert len(artifact_shots) == 2
        for shot in artifact_shots:
            response = client.get(f"/api/v1/projects/{project}/requests/{request_id}/images/{shot['sha256']}")
            assert response.status_code == 200
            assert response.headers["content-type"] == "image/png"
            assert hashlib.sha256(response.content).hexdigest() == shot["sha256"]


def test_missing_button_never_reaches_the_pr_gate(client, signed_in, engine, ui_flow):
    project, _, store, _ = ui_flow
    request_id, worker, check = reach_design(client, signed_in, engine, ui_flow, missing_button=True)
    run_jobs(engine, store, worker)
    qa_reports = reports(client, project, request_id, "browser_qa")
    assert len(qa_reports) == 2
    for qa in qa_reports:
        assert qa["passed"] is False
        assert qa["baseline_digest"] == check["baseline_digest"]
        failure = next(c for c in qa["criteria"] if c["id"] == "behaviour:new-button")
        assert failure["result"] == "fail" and failure["note"] == "step_failed:1"
        assert len(failure["keys"]) == 2
    assert worker.implement_runs == 2 and len(worker.qa_inputs) == 2
    assert worker.implementation_between_qa() == 1
    response = client.get(f"/api/v1/projects/{project}/requests/{request_id}")
    assert response.status_code == 200
    with engine.connect() as conn:
        assert (
            conn.scalar(
                select(t.gate.c.gate_run_id).where(t.gate.c.request_id == request_id, t.gate.c.kind == "pr")
            )
            is None
        )
        grants = conn.execute(select(t.retry_grant).where(t.retry_grant.c.request_id == request_id)).all()
        assert len(grants) == 1 and grants[0].cause == "browser_qa"
        cases = conn.execute(
            select(t.manager_case).where(
                t.manager_case.c.request_id == request_id,
                t.manager_case.c.state.in_(("queued", "asking")),
            )
        ).all()
        assert len(cases) == 1 and cases[0].stage_id == "browser_qa"
    # Hết lượt sửa tự động: dừng hẳn, chủ sở hữu quyết định thử lại.
    data = response.json()["request"]["data"]
    assert data["status"] == "blocked"
    with engine.connect() as conn:
        reason = conn.scalar(select(t.request.c.blocked_reason).where(t.request.c.id == request_id))
    assert reason == "manager_fixing"
