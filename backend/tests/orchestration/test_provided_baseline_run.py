"""Ảnh nạp thật đi qua worker tới cửa Plan."""

import json

import pytest
from sqlalchemy import insert, select

from aegisflow.context.config import ContextConfig
from aegisflow.contracts.artifacts import Plan
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.execution import provided_baseline_stage
from aegisflow.execution.fake_adapter import FakeAdapter
from aegisflow.orchestration.outputs import adapter_outputs
from aegisflow.orchestration.registry import RequestFlags
from tests.admin.test_baseline_import import import_case  # noqa: F401
from tests.api.test_controls import control
from tests.orchestration.conftest import REGISTRY, run_jobs
from tests.orchestration.test_design_stage_run import waiting_gate


class ProvidedPlan:
    def __init__(self, engine, case):
        self.engine, self.case = engine, case
        self.fake = FakeAdapter(REGISTRY)
        self.seen = []

    def run(self, data, output, stop):
        result = self.fake.run(data, output, stop)
        outputs = adapter_outputs(REGISTRY.stages[data.stage_id], data.workflow)
        if "plan" in outputs:
            self.seen.append(data.stage_id)
            error = provided_baseline_stage.run_provided_baseline_stage(
                self.engine,
                self.case.store,
                self.case.settings,
                root=self.case.root,
                docker=self.case.docker,
                stage_input=data,
                output_dir=output,
                clone=self.case.clone,
                registry=REGISTRY,
                context_config=ContextConfig(
                    profiles={}, skills=(), scripts={}, prompts={}, digest=REGISTRY.digest
                ),
            )
            return result.model_copy(update={"error_kind": error})
        return result


@pytest.mark.parametrize("imported", [True, False])
def test_import_to_plan_gate_and_skipped_design(
    import_case,  # noqa: F811
    engine,
    db,
    client,
    signed_in,
    owner,
    monkeypatch,
    imported,
):
    from aegisflow.design.ui_config import Viewport

    c = import_case
    with engine.begin() as conn:
        conn.execute(insert(t.project_member).values(project_id=c.project, actor_id=owner))
    c.config = c.config.model_copy(
        update={
            "states": {"default": c.config.states["ready"]},
            "viewports": (Viewport(width=2, height=3),),
        }
    )
    c.entries[0]["state"] = "default"
    (c.folder / "baseline.json").write_text(json.dumps(c.entries))
    (c.root / "config" / "ui" / f"{c.binding}.yaml").write_text(c.config.model_dump_json())
    monkeypatch.setattr(provided_baseline_stage, "browser_image", c.image_builder)
    digest = c.run()[0] if imported else None
    response = control(client, signed_in, db, c.project, c.request, "resume")
    assert response.status_code == 200
    adapter = ProvidedPlan(engine, c)
    run_jobs(engine, c.store, adapter)
    assert len(adapter.seen) == 1
    with engine.connect() as conn:
        plans = conn.execute(select(t.plan).where(t.plan.c.request_id == c.request)).all()
        gates = conn.execute(select(t.gate).where(t.gate.c.request_id == c.request)).all()
        row = conn.execute(select(t.request).where(t.request.c.id == c.request)).one()
    if imported:
        assert waiting_gate(engine, c.request).kind == "plan"
        assert len(gates) == 1
        assert Plan.model_validate(plans[0].payload).baseline_digest == digest
        gate = waiting_gate(engine, c.request)
        response = client.post(
            f"/api/v1/projects/{c.project}/requests/{c.request}/approvals",
            json={
                "gateRunId": gate.gate_run_id,
                "gate": "plan",
                "revision": gate.revision,
                "digest": gate.digest,
                "decision": "approve",
            },
            headers=signed_in
            | {
                "Idempotency-Key": "approve-imported-plan",
                "If-Match": etag_of(gate.gate_run_id, gate.revision),
            },
        )
        assert response.status_code == 200
        run_jobs(engine, c.store, adapter)
        with engine.connect() as conn:
            runs = conn.execute(select(t.stage_run).where(t.stage_run.c.request_id == c.request)).all()
        design = set(REGISTRY.workflows["feature"].design.stages)
        assert design
        resolved = REGISTRY.resolve(
            "feature",
            RequestFlags(
                touches_ui=True,
                touches_backend=False,
                has_approved_baseline=True,
            ),
        )
        assert {step.stage_id for step in resolved if step.skipped} >= design
        assert design.isdisjoint(run.stage_id for run in runs)
        assert waiting_gate(engine, c.request).kind == "pr"
    else:
        assert row.status == "blocked"
        assert plans == []
        assert gates == []
