from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

from sqlalchemy import insert

from aegisflow.contracts.artifacts import (
    ContextPack,
    DesignCheck,
    Plan,
    PlanTask,
    Prototype,
    PrototypeComponents,
    Screenshot,
)
from aegisflow.db import tables as t
from aegisflow.design.baselines import capture_environment
from aegisflow.design.browser_image import BrowserImage
from aegisflow.design.checks import DesignRun
from aegisflow.design.keys import comparison_key
from aegisflow.design.ui_config import UiConfig
from aegisflow.execution.adapter import StageArtifact, StageInput
from aegisflow.execution.checks import CheckOutcome
from aegisflow.execution.design_stage import run_design_stage
from aegisflow.orchestration.registry import load_registry
from tests.api.conftest import artifact_row

_DEFAULT_UI = object()


def _stage_data(engine, project, request, store, base_sha="a" * 40):
    registry = load_registry(Path(__file__).resolve().parents[3])
    patch_stage = next(
        key
        for key, item in registry.stages.items()
        if {output.name for output in item.outputs} >= {"patch", "prototype"}
    )
    design_stage_id = next(
        key
        for key, item in registry.stages.items()
        if {output.name for output in item.outputs} >= {"design_check", "screenshots"}
    )
    run_id, attempt_id = uuid4().hex, uuid4().hex
    with engine.begin() as conn:
        conn.execute(
            insert(t.stage_run).values(
                project_id=project,
                request_id=request,
                id=run_id,
                stage_id=design_stage_id,
                scope="request",
                revision=1,
                status="running",
                plan_version=1,
            )
        )
        conn.execute(
            insert(t.attempt).values(
                project_id=project,
                request_id=request,
                stage_run_id=run_id,
                id=attempt_id,
                generation=1,
                policy_epoch=0,
                holds_write=True,
                lease_expires_at=datetime(2030, 1, 1, tzinfo=UTC),
            )
        )
    patch = b"diff --git a/ui.txt b/ui.txt\nnew file mode 100644\n+ui\n"
    blob = store.write(patch)
    source_run, source_attempt = uuid4().hex, uuid4().hex
    with engine.begin() as conn:
        conn.execute(
            insert(t.stage_run).values(
                project_id=project,
                request_id=request,
                id=source_run,
                stage_id=patch_stage,
                scope="request",
                revision=1,
                status="succeeded",
            )
        )
        conn.execute(
            insert(t.attempt).values(
                project_id=project,
                request_id=request,
                stage_run_id=source_run,
                id=source_attempt,
                generation=1,
                policy_epoch=0,
                ended_at=datetime(2026, 12, 24, tzinfo=UTC),
            )
        )
        conn.execute(
            insert(t.artifact).values(
                **artifact_row(
                    project,
                    request,
                    source_run,
                    source_attempt,
                    "patch",
                    blob_sha256=blob,
                    sha256=blob,
                    size_bytes=len(patch),
                    base_sha=base_sha,
                    created_at="2026-12-24T00:00:00+00:00",
                    media_type="text/x-diff",
                )
            )
        )
    proto = Prototype(
        mode="route",
        preview_urls=(),
        states=(),
        components=PrototypeComponents(reused=(), created=()),
        preview_only_files=(),
        changes=(),
        patch_sha256=blob,
        snapshot_id="snapshot",
    )
    plan = Plan(
        version=1,
        digest="d" * 64,
        base_sha=base_sha,
        workflow="feature",
        acceptance_digest="e" * 64,
        config_digest="f" * 64,
        tasks=(
            PlanTask(
                key="TASK-1",
                title="Design",
                goal="Check the prototype",
                allowed_files=("ui.txt",),
                depends_on=(),
                tests=(),
                criteria=(),
                touches_ui=False,
                touches_backend=False,
                risk="low",
                skills=(),
            ),
        ),
        required_suites=(),
        missing_skills=(),
    )
    artifacts = {
        "prototype": StageArtifact.model_construct(
            id="prototype", sha256="b" * 64, content=proto.model_dump_json().encode()
        ),
        "plan": StageArtifact.model_construct(
            id="plan", sha256="c" * 64, content=plan.model_dump_json().encode()
        ),
    }
    data = StageInput.model_construct(
        project_id=project,
        request_id=request,
        request_key="REQ-001",
        title="Design",
        description=None,
        workflow="feature",
        touches_ui=True,
        touches_backend=False,
        stage_id=design_stage_id,
        task_key=None,
        run_id=run_id,
        attempt_id=attempt_id,
        generation=1,
        policy_epoch=0,
        plan_version=1,
        base_sha=base_sha,
        head_sha=None,
        snapshot_id="snapshot",
        artifacts=artifacts,
    )
    return registry, data, source_run


def _passed_run(image):
    key = comparison_key("/", "ready", "2x3", "en", "light", "v1")
    check = DesignCheck(
        hardcoded_values=(),
        axe=(),
        console_errors=(),
        screenshots=(Screenshot(comparison_key=key, path="shot.png", sha256="a" * 64),),
        passed=True,
    )
    environment = capture_environment(
        BrowserImage("sha256:" + "a" * 64, "Chrome test"),
        UiConfig(
            build=("true",),
            start=("true",),
            port=8000,
            ready_path="/",
            locale="en",
            theme="light",
            timezone="UTC",
            now=datetime(2026, 1, 1, tzinfo=UTC),
            states={},
        ),
    )
    return DesignRun(
        outcome=CheckOutcome(
            outputs={"design_check.json": check.model_dump_json().encode(), "screenshots": b"packed"},
            head_sha=None,
            error_kind=None,
            detail=None,
        ),
        check=check,
        images={key: image},
        environment=environment,
    )


def _invoke(
    engine,
    store,
    registry,
    data,
    root,
    output,
    check,
    *,
    monkeypatch,
    settings=None,
    commit=None,
    ui=_DEFAULT_UI,
):
    from aegisflow.execution import design_stage

    monkeypatch.setattr(
        design_stage,
        "build_pack",
        lambda *args: ContextPack.model_construct(),
    )

    def load_ui(*args):
        if isinstance(ui, Exception):
            raise ui
        if callable(ui):
            return ui(*args)
        return object() if ui is _DEFAULT_UI else ui

    monkeypatch.setattr(design_stage, "load_ui", load_ui)
    monkeypatch.setattr(
        design_stage, "prototype_commit", commit or (lambda *args, **kwargs: ("c" * 40, None))
    )
    settings = settings or SimpleNamespace(dependencies="off", browser_tools=lambda: object())
    return run_design_stage(
        engine,
        store,
        cast(Any, settings),
        registry,
        cast(Any, SimpleNamespace(digest="d" * 64)),
        root=Path(root),
        docker=cast(Any, SimpleNamespace(install_id="design-test")),
        design_check=lambda **kwargs: check(**kwargs),
        stage_input=data,
        output_dir=output,
        stop=lambda: False,
        clone=root,
    )
