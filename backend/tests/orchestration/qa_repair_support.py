"""Fixture worker QA dùng chung."""

import hashlib
import json

from sqlalchemy import select

from aegisflow.contracts.artifacts import Plan, digest_of
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.execution.fake_adapter import FakeAdapter
from aegisflow.orchestration.outputs import adapter_outputs, file_name
from tests.orchestration.conftest import REGISTRY


class QaWorker:
    def __init__(self, system, clone):
        self.system, self.clone = system, clone
        self.fake = FakeAdapter(REGISTRY)
        self.qa_inputs = []
        self.implement_runs = 0
        self.baseline_digest: str | None = None

    def run(self, stage_input, output_dir, stop):
        outputs = adapter_outputs(REGISTRY.stages[stage_input.stage_id], stage_input.workflow)
        if outputs == frozenset({"design_check", "screenshots"}) or outputs == frozenset(
            {"browser_qa", "screenshots"}
        ):
            if "browser_qa" in outputs:
                self.qa_inputs.append(stage_input)
            return self.system.run(stage_input, output_dir, stop, clone=self.clone, outputs=outputs)
        if {"diff", "handoff"} <= outputs:
            self.implement_runs += 1
        result = self.fake.run(stage_input, output_dir, stop)
        if "plan" in outputs and self.baseline_digest is not None:
            path = output_dir / file_name("plan")
            plan = Plan.model_validate_json(path.read_bytes()).model_copy(
                update={"baseline_digest": self.baseline_digest}
            )
            plan = plan.model_copy(update={"digest": digest_of(plan, {"digest"})})
            path.write_text(plan.model_dump_json())
        if {"patch", "prototype"} <= outputs:
            path = output_dir / file_name("prototype")
            patch = (output_dir / file_name("patch")).read_bytes()
            path.write_text(
                json.dumps(
                    json.loads(path.read_bytes()) | {"patch_sha256": hashlib.sha256(patch).hexdigest()}
                )
            )
        return result


def _waiting_gate(engine, request_id):
    with engine.connect() as conn:
        return conn.execute(
            select(t.gate)
            .join(
                t.stage_run,
                (t.stage_run.c.project_id == t.gate.c.project_id)
                & (t.stage_run.c.id == t.gate.c.gate_run_id),
            )
            .where(t.gate.c.request_id == request_id, t.stage_run.c.status == "waiting_approval")
        ).one()


def _approve(client, signed_in, project, request_id, gate):
    response = client.post(
        f"/api/v1/projects/{project}/requests/{request_id}/approvals",
        json={
            "gateRunId": gate.gate_run_id,
            "gate": gate.kind,
            "revision": gate.revision,
            "digest": gate.digest,
            "decision": "approve",
        },
        headers=signed_in
        | {"Idempotency-Key": f"approve-{gate.kind}", "If-Match": etag_of(gate.gate_run_id, gate.revision)},
    )
    assert response.status_code == 200
