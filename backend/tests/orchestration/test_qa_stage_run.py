"""Browser QA nhận đầu vào đã lưu qua worker bền."""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from sqlalchemy import insert, select, update

from aegisflow.api.blobs import BlobStore
from aegisflow.api.decisions import approval_blockers
from aegisflow.contracts.artifacts import (
    BrowserCriterion,
    BrowserQa,
    BrowserRoute,
    ContextPack,
    Screenshot,
)
from aegisflow.contracts.entities import ErrorKind
from aegisflow.db import tables as t
from aegisflow.design.baselines import insert_baseline, prepare_baseline
from aegisflow.design.qa_stage import QaRun
from aegisflow.execution import design_stage, qa_stage
from aegisflow.execution.checks import CheckOutcome
from aegisflow.execution.system_stages import SystemStages
from tests.api.test_fake_planning import create_and_drain
from tests.design.test_baselines import png
from tests.orchestration.conftest import REGISTRY, run_jobs
from tests.orchestration.design_stage_support import _passed_run
from tests.orchestration.qa_repair_support import QaWorker, _approve, _waiting_gate


@pytest.mark.parametrize(
    "qa_result,expected_calls,manager_enabled",
    [
        ("pass", 1, True),
        ("fail", 2, False),
        ("fail", 2, True),
        ("environment", 1, True),
        ("superseded", 1, True),
        ("corrupt", 1, True),
        ("newer", 1, True),
        ("other-request", 1, True),
        ("missing-prototype", 1, True),
    ],
)
def test_browser_qa_worker_loads_approved_inputs_and_routes_outcomes(
    client,
    signed_in,
    member_project,
    bind_repository,
    engine,
    tmp_path,
    monkeypatch,
    qa_result,
    expected_calls,
    make_request,
    request,
    manager_enabled,
):
    if not manager_enabled:
        request.getfixturevalue("manager_fix_off")
    project = member_project("qa-worker-" + qa_result)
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
        outcome = run.outcome.model_copy(update={"head_sha": kwargs["commit_sha"]})
        return type(run)(outcome=outcome, check=run.check, images=run.images, environment=run.environment)

    received = []

    def browser_qa(**kwargs):
        received.append(kwargs)
        if qa_result == "environment":
            return QaRun(
                CheckOutcome(
                    outputs={},
                    head_sha=None,
                    error_kind=ErrorKind.ENVIRONMENT_MISSING,
                    detail="docker_missing",
                ),
                None,
            )
        passed = qa_result in {"pass", "newer"}
        report = BrowserQa(
            baseline_digest=kwargs["baseline"].digest,
            routes=(
                BrowserRoute(
                    url="/",
                    console_errors=(),
                    request_errors=(),
                    axe=(),
                    screenshot=Screenshot(comparison_key="route", path="qa.png", sha256="a" * 64),
                ),
            ),
            visual_diff=(),
            criteria=() if passed else (BrowserCriterion(id="app", result="fail", note="app"),),
            passed=passed,
        )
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
    adapter = QaWorker(system, tmp_path)
    request = create_and_drain(
        client, signed_in, engine, store, project, workflow="feature", touches_ui=True, drain=False
    )
    run_jobs(engine, store, adapter)
    _approve(client, signed_in, project, request.id, _waiting_gate(engine, request.id))
    run_jobs(engine, store, adapter)
    _approve(client, signed_in, project, request.id, _waiting_gate(engine, request.id))
    if qa_result in {"superseded", "corrupt", "missing-prototype"}:
        with engine.begin() as conn:
            artifact = conn.execute(
                select(t.artifact).where(
                    t.artifact.c.request_id == request.id, t.artifact.c.kind == "design_check"
                )
            ).one()
            if qa_result == "missing-prototype":
                conn.execute(
                    update(t.attempt)
                    .where(t.attempt.c.id == artifact.attempt_id)
                    .values(input_artifact_ids=[])
                )
            if qa_result == "superseded":
                conn.execute(
                    update(t.stage_run)
                    .where(t.stage_run.c.id == artifact.stage_run_id)
                    .values(reason="superseded")
                )
        if qa_result == "corrupt":
            path = store._path(artifact.blob_sha256)
            path.chmod(0o600)
            path.write_bytes(b"corrupt")
    if qa_result == "other-request":
        other = make_request(project)
        with engine.connect() as conn:
            original = (
                conn.execute(
                    select(t.artifact).where(
                        t.artifact.c.request_id == request.id, t.artifact.c.kind == "design_check"
                    )
                )
                .mappings()
                .one()
            )
        with store.open(original["blob_sha256"]) as handle:
            check = json.loads(handle.read())
        check["baseline_digest"] = "f" * 64
        raw = json.dumps(check).encode()
        digest = store.write(raw)
        run_id, attempt_id = uuid4().hex, uuid4().hex
        with engine.begin() as conn:
            conn.execute(
                insert(t.stage_run).values(
                    project_id=project,
                    request_id=other,
                    id=run_id,
                    stage_id=next(
                        key
                        for key, stage in REGISTRY.stages.items()
                        if {o.name for o in stage.outputs} == {"design_check", "screenshots"}
                    ),
                    scope="request",
                    revision=1,
                    status="succeeded",
                )
            )
            conn.execute(
                insert(t.attempt).values(
                    project_id=project,
                    request_id=other,
                    stage_run_id=run_id,
                    id=attempt_id,
                    generation=1,
                    policy_epoch=0,
                    holds_write=False,
                )
            )
            conn.execute(
                insert(t.artifact).values(
                    dict(original)
                    | {
                        "id": uuid4().hex,
                        "request_id": other,
                        "stage_run_id": run_id,
                        "attempt_id": attempt_id,
                        "sha256": digest,
                        "blob_sha256": digest,
                        "size_bytes": len(raw),
                        "content": check,
                    }
                )
            )
            conn.execute(
                update(t.approval)
                .where(t.approval.c.request_id == request.id, t.approval.c.gate == "design")
                .values(digest=digest)
            )
    approved = None
    approved_patch = None
    if qa_result == "newer":
        with engine.connect() as conn:
            original = (
                conn.execute(
                    select(t.artifact).where(
                        t.artifact.c.request_id == request.id, t.artifact.c.kind == "prototype"
                    )
                )
                .mappings()
                .one()
            )
            approved = conn.scalar(
                select(t.ui_baseline.c.digest).where(t.ui_baseline.c.request_id == request.id)
            )
        with store.open(original["blob_sha256"]) as handle:
            prototype = json.loads(handle.read())
        approved_patch = prototype["patch_sha256"]
        prototype["patch_sha256"] = "e" * 64
        raw = json.dumps(prototype).encode()
        digest = store.write(raw)
        design = _passed_run(png())
        assert design.environment is not None
        prepared = prepare_baseline(
            store, source="design", base_sha="f" * 40, environment=design.environment, images=design.images
        )
        with engine.begin() as conn:
            newer = insert_baseline(conn, prepared, project_id=project, request_id=request.id)
            conn.execute(
                insert(t.artifact).values(
                    dict(original)
                    | {
                        "id": uuid4().hex,
                        "sha256": digest,
                        "blob_sha256": digest,
                        "size_bytes": len(raw),
                        "content": prototype,
                        "revision": original["revision"] + 1,
                        "created_at": datetime.now(UTC) + timedelta(days=1),
                    }
                )
            )
        assert newer.digest != approved
    run_jobs(engine, store, adapter)

    with engine.connect() as conn:
        persisted = conn.execute(
            select(t.stage_run.c.stage_id, t.stage_run.c.status, t.stage_run.c.reason)
            .where(t.stage_run.c.request_id == request.id)
            .order_by(t.stage_run.c.seq)
        ).all()
        request_status = conn.scalar(select(t.request.c.status).where(t.request.c.id == request.id))
        grants = conn.scalar(select(t.retry_grant.c.id).where(t.retry_grant.c.request_id == request.id))
    assert len(adapter.qa_inputs) == expected_calls, [
        (row.stage_id, row.status, row.reason)
        for row in persisted
        if row.stage_id in {item.stage_id for item in adapter.qa_inputs} or row.status == "failed"
    ] + [("request", request_status, grants)]
    assert len(received) == (
        0 if qa_result in {"superseded", "corrupt", "other-request", "missing-prototype"} else expected_calls
    )
    if received:
        assert received[0]["baseline"].source == "design"
        assert received[0]["prototype"] is not None
        assert received[0]["candidate_sha"] == adapter.qa_inputs[0].head_sha
    if qa_result == "newer":
        assert approved is not None and approved_patch is not None
        assert received[0]["baseline"].digest == approved
        assert received[0]["prototype"].patch_sha256 == approved_patch
    first = adapter.qa_inputs[0]
    assert "plan" not in first.artifacts and "design_check" not in first.artifacts
    assert adapter.implement_runs == (2 if qa_result == "fail" else 1)
    if qa_result == "fail":
        assert request_status == ("blocked" if manager_enabled else "failed")
        if manager_enabled:
            with engine.connect() as conn:
                case = conn.execute(
                    select(t.manager_case).where(t.manager_case.c.request_id == request.id)
                ).one()
                assert (case.blocked_reason, case.original_status) == ("retry_limit", "failed")
        assert sum(row.status == "failed" and row.stage_id == first.stage_id for row in persisted) == 2
    if qa_result in {"environment", "superseded", "corrupt", "other-request", "missing-prototype"}:
        assert grants is None
    if qa_result == "pass":
        with engine.connect() as conn:
            qa = conn.scalar(
                select(t.artifact.c.id).where(
                    t.artifact.c.request_id == request.id, t.artifact.c.kind == "browser_qa"
                )
            )
            current = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
            pr_gate = conn.execute(
                select(t.gate).where(t.gate.c.request_id == request.id, t.gate.c.kind == "pr")
            ).first()
            assert pr_gate is not None, conn.execute(
                select(t.attempt.c.error_kind)
                .join(t.stage_run, t.stage_run.c.id == t.attempt.c.stage_run_id)
                .where(t.stage_run.c.request_id == request.id, t.stage_run.c.status == "failed")
            ).all()
            blockers = approval_blockers(conn, current, pr_gate, cast(Any, system.settings))
        assert qa is not None
        assert "browser_qa_required" not in blockers


@pytest.mark.parametrize("qa_result,expected_calls", [("pass", 1), ("fail", 2), ("environment", 1)])
def test_refactor_worker_uses_approved_plan_baseline(
    client,
    signed_in,
    member_project,
    bind_repository,
    engine,
    tmp_path,
    monkeypatch,
    qa_result,
    expected_calls,
):
    project = member_project("qa-refactor-worker-" + qa_result)
    bind_repository(project)
    store = BlobStore(tmp_path / "store")
    monkeypatch.setattr(
        qa_stage,
        "load_candidate",
        lambda *args, **kwargs: SimpleNamespace(head_sha=kwargs["stage_input"].head_sha),
    )
    monkeypatch.setattr(
        qa_stage,
        "stage_environment",
        lambda *args, **kwargs: (object(), object(), ContextPack.model_construct(), object(), object()),
    )
    received = []

    def browser_qa(**kwargs):
        received.append(kwargs)
        if qa_result == "environment":
            return QaRun(
                CheckOutcome(
                    outputs={},
                    head_sha=None,
                    error_kind=ErrorKind.ENVIRONMENT_MISSING,
                    detail="docker_missing",
                ),
                None,
            )
        report = BrowserQa(
            baseline_digest=kwargs["baseline"].digest,
            routes=(
                BrowserRoute(
                    url="/",
                    console_errors=(),
                    request_errors=(),
                    axe=(),
                    screenshot=Screenshot(comparison_key="route", path="qa.png", sha256="a" * 64),
                ),
            ),
            visual_diff=(),
            criteria=() if qa_result == "pass" else (BrowserCriterion(id="app", result="fail", note="app"),),
            passed=qa_result == "pass",
        )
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
        browser_qa=browser_qa,
        registry=REGISTRY,
        context_config=cast(Any, SimpleNamespace(digest="d" * 64)),
    )
    adapter = QaWorker(system, tmp_path)
    request = create_and_drain(
        client, signed_in, engine, store, project, workflow="refactor", touches_ui=True, drain=False
    )
    design = _passed_run(png())
    assert design.environment is not None
    prepared = prepare_baseline(
        store, source="base", base_sha="a" * 40, environment=design.environment, images=design.images
    )
    with engine.begin() as conn:
        baseline = insert_baseline(conn, prepared, project_id=project, request_id=request.id)
    adapter.baseline_digest = baseline.digest
    run_jobs(engine, store, adapter)
    _approve(client, signed_in, project, request.id, _waiting_gate(engine, request.id))
    run_jobs(engine, store, adapter)
    assert len(received) == expected_calls
    assert received[0]["baseline"].digest == baseline.digest
    assert received[0]["prototype"] is None
    assert received[0]["candidate_sha"] == adapter.qa_inputs[0].head_sha
    assert adapter.implement_runs == (2 if qa_result == "fail" else 1)
