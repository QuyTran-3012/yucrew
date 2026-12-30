"""Baseline Browser QA phải bám đúng quyết định đã duyệt."""

from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import insert

from aegisflow.api.blobs import BlobStore
from aegisflow.contracts.artifacts import ContextPack, Plan
from aegisflow.contracts.entities import ErrorKind
from aegisflow.db import tables as t
from aegisflow.design.baselines import insert_baseline, prepare_baseline
from aegisflow.design.errors import DesignRejected
from aegisflow.design.qa_stage import QaRun
from aegisflow.execution.adapter import StageInput
from aegisflow.execution.checks import CheckOutcome
from aegisflow.execution.qa_stage import approved_baseline, run_qa_stage
from tests.design.test_baselines import png
from tests.orchestration.design_stage_support import _passed_run, _stage_data


def test_refactor_uses_the_baseline_digest_from_its_plan(db, engine, make_project, make_request, tmp_path):
    project = make_project("qa-refactor-baseline")
    request = make_request(project)
    store = BlobStore(tmp_path / "store")
    design = _passed_run(png())
    assert design.environment is not None
    assert design.check is not None
    prepared = prepare_baseline(
        store,
        source="base",
        base_sha="a" * 40,
        environment=design.environment,
        images=design.images,
    )
    with engine.begin() as conn:
        baseline = insert_baseline(conn, prepared, project_id=project, request_id=request)
        newer = insert_baseline(
            conn,
            prepare_baseline(
                store,
                source="base",
                base_sha="c" * 40,
                environment=design.environment,
                images=design.images,
            ),
            project_id=project,
            request_id=request,
        )
    plan = Plan.model_construct(baseline_digest=baseline.digest)
    stage_input = StageInput.model_construct(
        project_id=project, request_id=request, workflow="refactor", touches_ui=True
    )
    registry = _stage_data(engine, project, request, store)[0]
    with engine.connect() as conn:
        found = approved_baseline(conn, store, registry, stage_input, plan)
    assert found.digest == baseline.digest
    assert found.source == "base"
    assert newer.digest != found.digest


@pytest.mark.parametrize("decision,active", [("rejected", True), ("approved", False)])
def test_rejected_or_inactive_design_approval_never_selects_a_baseline(
    db, engine, make_project, make_request, owner, decision, active, tmp_path
):
    project = make_project("qa-no-approval")
    request = make_request(project)
    stage_run, artifact_digest = "design-run", "b" * 64
    with engine.begin() as conn:
        conn.execute(
            insert(t.stage_run).values(
                project_id=project,
                request_id=request,
                id=stage_run,
                stage_id="gate_design",
                scope="request",
                revision=1,
                status="succeeded",
            )
        )
        conn.execute(
            insert(t.gate).values(
                project_id=project,
                request_id=request,
                gate_run_id=stage_run,
                kind="design",
                target_revision=1,
                revision=1,
                digest=artifact_digest,
                blockers=[],
            )
        )
        conn.execute(
            insert(t.approval).values(
                project_id=project,
                request_id=request,
                id="approval-qa",
                gate_run_id=stage_run,
                gate="design",
                target_id=request,
                revision=1,
                digest=artifact_digest,
                decision=decision,
                actor_id=owner,
                active=active,
            )
        )
    stage_input = StageInput.model_construct(
        project_id=project,
        request_id=request,
        workflow="feature",
        touches_ui=True,
        touches_backend=False,
        artifacts={},
    )
    store = BlobStore(tmp_path / "store")
    registry = _stage_data(engine, project, request, store)[0]
    with engine.connect() as conn, pytest.raises(DesignRejected, match="baseline_missing"):
        approved_baseline(conn, store, registry, stage_input, Plan.model_construct())


def test_qa_stage_writes_report_for_candidate_and_uses_approved_baseline(
    db, engine, make_project, make_request, tmp_path, monkeypatch
):
    from aegisflow.execution import qa_stage

    project = make_project("qa-stage-output")
    request = make_request(project, status="running")
    store = BlobStore(tmp_path / "store")
    registry, source, _ = _stage_data(engine, project, request, store)
    design = _passed_run(png())
    assert design.environment is not None
    check = design.check
    assert check is not None
    prepared = prepare_baseline(
        store,
        source="base",
        base_sha=source.base_sha,
        environment=design.environment,
        images=design.images,
    )
    with engine.begin() as conn:
        baseline = insert_baseline(conn, prepared, project_id=project, request_id=request)
    plan = Plan.model_validate_json(source.artifacts["plan"].content).model_copy(
        update={"baseline_digest": baseline.digest}
    )
    stage_input = source.model_copy(
        update={
            "workflow": "refactor",
            "touches_ui": True,
        }
    )
    monkeypatch.setattr(qa_stage, "_approved_plan", lambda *args: plan)
    candidate = SimpleNamespace(head_sha="c" * 40)
    monkeypatch.setattr(qa_stage, "load_candidate", lambda *args, **kwargs: candidate)
    monkeypatch.setattr(
        qa_stage,
        "stage_environment",
        lambda *args, **kwargs: (object(), object(), ContextPack.model_construct(), object(), object()),
    )
    expected = []

    def runner(**kwargs):
        expected.append(kwargs["read_expected"](check.screenshots[0].comparison_key))
        return QaRun(
            CheckOutcome(
                outputs={"browser_qa.json": b"qa", "screenshots": b"shots"},
                head_sha=None,
                error_kind=None,
                detail=None,
            ),
            None,
        )

    output = tmp_path / "output"
    output.mkdir()
    result = run_qa_stage(
        engine,
        store,
        cast(Any, SimpleNamespace(dependencies="off")),
        registry,
        cast(Any, SimpleNamespace(digest="d" * 64)),
        root=tmp_path,
        docker=cast(Any, SimpleNamespace(install_id="qa-test")),
        stage_input=stage_input,
        output_dir=output,
        stop=lambda: False,
        clone=tmp_path,
        qa_runner=runner,
    )
    assert result.error_kind is None
    assert result.head_sha == candidate.head_sha
    assert expected == [png()]
    assert (output / "browser_qa.json").read_bytes() == b"qa"
    assert (output / "screenshots").read_bytes() == b"shots"


def test_qa_environment_error_does_not_write_report(
    db, engine, make_project, make_request, tmp_path, monkeypatch
):
    from aegisflow.execution import qa_stage

    project = make_project("qa-environment-error")
    request = make_request(project, status="running")
    store = BlobStore(tmp_path / "store")
    registry, source, _ = _stage_data(engine, project, request, store)
    stage_input = source.model_copy(update={"workflow": "refactor", "touches_ui": True})
    design = _passed_run(png())
    assert design.environment is not None
    prepared = prepare_baseline(
        store,
        source="base",
        base_sha=source.base_sha,
        environment=design.environment,
        images=design.images,
    )
    with engine.begin() as conn:
        baseline = insert_baseline(conn, prepared, project_id=project, request_id=request)
    plan = Plan.model_validate_json(source.artifacts["plan"].content).model_copy(
        update={"baseline_digest": baseline.digest}
    )
    monkeypatch.setattr(qa_stage, "_approved_plan", lambda *args: plan)
    monkeypatch.setattr(
        qa_stage, "load_candidate", lambda *args, **kwargs: SimpleNamespace(head_sha="c" * 40)
    )
    monkeypatch.setattr(
        qa_stage,
        "stage_environment",
        lambda *args, **kwargs: (object(), object(), ContextPack.model_construct(), object(), object()),
    )
    output = tmp_path / "output"
    output.mkdir()
    result = run_qa_stage(
        engine,
        store,
        cast(Any, SimpleNamespace(dependencies="off")),
        registry,
        cast(Any, SimpleNamespace(digest="d" * 64)),
        root=tmp_path,
        docker=cast(Any, SimpleNamespace(install_id="qa-test")),
        stage_input=stage_input,
        output_dir=output,
        stop=lambda: False,
        clone=tmp_path,
        qa_runner=lambda **_: QaRun(
            CheckOutcome(
                outputs={"browser_qa.json": b"unverified", "screenshots": b""},
                head_sha=None,
                error_kind=ErrorKind.ENVIRONMENT_MISSING,
                detail="baseline_corrupt",
            ),
            None,
        ),
    )
    assert result.error_kind is ErrorKind.ENVIRONMENT_MISSING
    assert tuple(output.iterdir()) == ()


def test_candidate_database_error_is_not_a_repairable_invalid_artifact(
    db, engine, make_project, make_request, tmp_path, monkeypatch
):
    from aegisflow.execution import qa_stage

    project = make_project("qa-candidate-db-error")
    request = make_request(project)
    store = BlobStore(tmp_path / "store")
    registry, source, _ = _stage_data(engine, project, request, store)
    source = source.model_copy(update={"workflow": "refactor"})
    monkeypatch.setattr(qa_stage, "_approved_plan", lambda *args: Plan.model_construct())
    monkeypatch.setattr(qa_stage, "approved_baseline", lambda *args: object())

    def fail(*args, **kwargs):
        raise RuntimeError("database_unavailable")

    monkeypatch.setattr(qa_stage, "load_candidate", fail)
    with pytest.raises(RuntimeError, match="database_unavailable"):
        run_qa_stage(
            engine,
            store,
            cast(Any, object()),
            registry,
            cast(Any, object()),
            root=tmp_path,
            docker=None,
            stage_input=source,
            output_dir=tmp_path,
            stop=lambda: False,
            clone=tmp_path,
        )


@pytest.mark.parametrize("source", ["provided", "design"])
def test_provided_baseline_requires_provided_source(db, engine, make_project, make_request, tmp_path, source):
    from sqlalchemy import update

    project = make_project("qa-provided")
    request = make_request(project)
    store = BlobStore(tmp_path / "store")
    design = _passed_run(png())
    assert design.environment is not None
    prepared = prepare_baseline(
        store, source=source, base_sha="a" * 40, environment=design.environment, images=design.images
    )
    with engine.begin() as conn:
        conn.execute(update(t.request).where(t.request.c.id == request).values(has_approved_baseline=True))
        baseline = insert_baseline(conn, prepared, project_id=project, request_id=request)
    stage_input = StageInput.model_construct(
        project_id=project, request_id=request, workflow="feature", touches_ui=True, touches_backend=False
    )
    registry = _stage_data(engine, project, request, store)[0]
    plan = Plan.model_construct(baseline_digest=baseline.digest)
    with engine.connect() as conn:
        if source == "provided":
            assert approved_baseline(conn, store, registry, stage_input, plan).digest == baseline.digest
        else:
            with pytest.raises(DesignRejected, match="baseline_missing"):
                approved_baseline(conn, store, registry, stage_input, plan)
