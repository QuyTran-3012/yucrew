"""Luồng duyệt thiết kế qua worker và API."""

import json
from types import SimpleNamespace
from typing import Any, cast

from sqlalchemy import select

from aegisflow.api.blobs import BlobStore
from aegisflow.contracts.artifacts import ContextPack
from aegisflow.db import tables as t
from aegisflow.db.engine import etag_of
from aegisflow.execution import design_stage
from aegisflow.execution.system_stages import SystemStages
from aegisflow.orchestration.outputs import adapter_outputs, file_name
from tests.api.conftest import *  # noqa: F403
from tests.api.test_fake_planning import create_and_drain
from tests.design.test_baselines import png
from tests.orchestration.conftest import REGISTRY, run_jobs, simulated_binding  # noqa: F401
from tests.orchestration.conftest import bind_repository as worker_repository
from tests.orchestration.design_stage_support import _passed_run
from tests.orchestration.qa_repair_support import QaWorker, _approve, _waiting_gate

bind_repository = worker_repository


class CommentWorker(QaWorker):
    def run(self, stage_input, output_dir, stop):
        result = super().run(stage_input, output_dir, stop)
        outputs = adapter_outputs(REGISTRY.stages[stage_input.stage_id], stage_input.workflow)
        if {"patch", "prototype"} <= outputs:
            path = output_dir / file_name("prototype")
            prototype = json.loads(path.read_bytes())
            prototype["components"]["created"] = [{"name": "NewButton", "path": "src/button.tsx"}]
            path.write_text(json.dumps(prototype))
        return result


def test_an_open_comment_holds_the_design_gate(
    client, signed_in, member_project, bind_repository, engine, settings, tmp_path, monkeypatch
):
    project = member_project("ui-comment-flow")
    bind_repository(project)
    store = BlobStore(settings.data_dir)
    monkeypatch.setattr(design_stage, "build_pack", lambda *args: ContextPack.model_construct())
    monkeypatch.setattr(design_stage, "load_ui", lambda *args: object())
    monkeypatch.setattr(design_stage, "prototype_commit", lambda *args, **kwargs: ("c" * 40, None))

    def check(**kwargs):
        run = _passed_run(png())
        return type(run)(
            outcome=run.outcome.model_copy(update={"head_sha": kwargs["commit_sha"]}),
            check=run.check,
            images=run.images,
            environment=run.environment,
        )

    system = SystemStages(
        engine,
        store,
        cast(Any, SimpleNamespace(github="simulated", dependencies="off", browser_tools=lambda: object())),
        root=tmp_path,
        docker=cast(Any, SimpleNamespace(install_id="ui-comment")),
        design_check=check,
        registry=REGISTRY,
        context_config=cast(Any, SimpleNamespace(digest="d" * 64)),
    )
    worker = CommentWorker(system, tmp_path)
    request = create_and_drain(
        client, signed_in, engine, store, project, workflow="ui-feature", touches_ui=True, drain=False
    )
    run_jobs(engine, store, worker)
    plan_gate = _waiting_gate(engine, request.id)
    assert plan_gate.kind == "plan"
    _approve(client, signed_in, project, request.id, plan_gate)
    run_jobs(engine, store, worker)
    gate = _waiting_gate(engine, request.id)
    assert gate.kind == "design"
    url = f"/api/v1/projects/{project}/requests/{request.id}"
    opened = client.post(
        f"{url}/design-threads",
        json={
            "targetKind": "component",
            "targetId": "NewButton",
            "body": "Please review",
            "digest": gate.digest,
        },
        headers=signed_in | {"Idempotency-Key": "open-comment"},
    )
    assert opened.status_code == 200
    thread_id = opened.json()["value"]["threadId"]
    decision = {
        "gateRunId": gate.gate_run_id,
        "gate": gate.kind,
        "revision": gate.revision,
        "digest": gate.digest,
        "decision": "approve",
    }
    headers = signed_in | {"If-Match": etag_of(gate.gate_run_id, gate.revision)}
    blocked = client.post(f"{url}/approvals", json=decision, headers=headers | {"Idempotency-Key": "blocked"})
    assert (blocked.status_code, blocked.json()["reasons"]) == (422, ["design_threads_open"])
    closed = client.post(
        f"{url}/design-threads/{thread_id}/close",
        json={"revision": 1, "reason": "Resolved"},
        headers=signed_in | {"Idempotency-Key": "close-comment", "If-Match": etag_of(thread_id, 1)},
    )
    assert closed.status_code == 200
    approved = client.post(
        f"{url}/approvals", json=decision, headers=headers | {"Idempotency-Key": "approved"}
    )
    assert approved.status_code == 200
    with engine.connect() as conn:
        assert (
            conn.scalar(
                select(t.approval.c.digest).where(
                    t.approval.c.gate_run_id == gate.gate_run_id, t.approval.c.decision == "approved"
                )
            )
            == gate.digest
        )
