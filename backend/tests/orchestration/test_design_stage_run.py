"""Bước kiểm thiết kế thật chạy qua `run_stage` tới cửa duyệt."""

import hashlib
import json
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import select

from aegisflow.api.blobs import BlobStore
from aegisflow.contracts.artifacts import ContextPack, DesignCheck
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.execution import design_stage
from aegisflow.execution.fake_adapter import FakeAdapter
from aegisflow.execution.system_stages import SystemStages
from aegisflow.orchestration.outputs import adapter_outputs, file_name
from tests.api.test_fake_planning import create_and_drain
from tests.design.test_baselines import png
from tests.orchestration.conftest import REGISTRY, run_jobs
from tests.orchestration.design_stage_support import _passed_run

HEAD = "c" * 40


class OnlyDesign:
    """Các bước khác vẫn mô phỏng."""

    def __init__(self, system, clone):
        self.system, self.clone, self.fake = system, clone, FakeAdapter(REGISTRY)
        self.checked = []

    def run(self, stage_input, output_dir, stop):
        outputs = adapter_outputs(REGISTRY.stages[stage_input.stage_id], stage_input.workflow)
        if "design_check" not in outputs:
            result = self.fake.run(stage_input, output_dir, stop)
            if {"patch", "prototype"} <= outputs:  # lượt thật ghi mã của chính bản vá
                path = output_dir / file_name("prototype")
                patch = (output_dir / file_name("patch")).read_bytes()
                value = json.loads(path.read_bytes()) | {"patch_sha256": hashlib.sha256(patch).hexdigest()}
                path.write_text(json.dumps(value))
            return result
        self.checked.append(stage_input)
        return self.system.run(stage_input, output_dir, stop, clone=self.clone, outputs=outputs)


def waiting_gate(engine, request_id):
    run = (t.stage_run.c.project_id == t.gate.c.project_id) & (t.stage_run.c.id == t.gate.c.gate_run_id)
    with engine.connect() as conn:
        return conn.execute(
            select(t.gate)
            .join(t.stage_run, run)
            .where(t.gate.c.request_id == request_id, t.stage_run.c.status == "waiting_approval")
        ).one()


@pytest.mark.parametrize("workflow", ["feature", "ui-feature"])
def test_accepted_check_opens_the_design_gate_that_leads_to_the_baseline(
    client, signed_in, member_project, bind_repository, engine, tmp_path, monkeypatch, workflow
):
    project = member_project("design-run")
    bind_repository(project)
    store = BlobStore(tmp_path / "store")
    monkeypatch.setattr(design_stage, "build_pack", lambda *args: ContextPack.model_construct())
    monkeypatch.setattr(design_stage, "load_ui", lambda *args: object())
    monkeypatch.setattr(design_stage, "prototype_commit", lambda *args, **kwargs: (HEAD, None))

    def check(**kwargs):
        run = _passed_run(png())
        outcome = run.outcome.model_copy(update={"head_sha": kwargs["commit_sha"]})
        return type(run)(outcome=outcome, check=run.check, images=run.images, environment=run.environment)

    system = SystemStages(
        engine,
        store,
        cast(Any, SimpleNamespace(github="simulated", dependencies="off", browser_tools=lambda: object())),
        root=tmp_path,
        docker=cast(Any, SimpleNamespace(install_id="design-run")),
        design_check=check,
        registry=REGISTRY,
        context_config=cast(Any, SimpleNamespace(digest="d" * 64)),
    )
    adapter = OnlyDesign(system, tmp_path)
    request = create_and_drain(
        client, signed_in, engine, store, project, workflow=workflow, touches_ui=True, drain=False
    )
    run_jobs(engine, store, adapter)
    gate = waiting_gate(engine, request.id)
    assert gate.kind == "plan"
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
    run_jobs(engine, store, adapter)

    assert len(adapter.checked) == 1
    gate = waiting_gate(engine, request.id)
    assert gate.kind == "design"
    with engine.connect() as conn:
        artifact = conn.execute(
            select(t.artifact).where(
                t.artifact.c.stage_run_id == adapter.checked[0].run_id, t.artifact.c.kind == "design_check"
            )
        ).one()
        baselines = conn.execute(select(t.ui_baseline).where(t.ui_baseline.c.request_id == request.id)).all()
    if artifact.content is not None:
        found = DesignCheck.model_validate(artifact.content)
    else:
        with store.open(artifact.blob_sha256) as handle:
            found = DesignCheck.model_validate_json(handle.read())
    assert [row.digest for row in baselines] == [found.baseline_digest]
