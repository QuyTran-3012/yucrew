"""Chạy bước kiểm tra thiết kế và lưu ảnh chuẩn."""

import hashlib
from pathlib import Path

from sqlalchemy import Engine, select

from aegisflow.api.blobs import BlobStore
from aegisflow.context.config import ContextConfig
from aegisflow.context.pack import build_pack
from aegisflow.contracts.artifacts import DesignCheck, Plan, Prototype, parse_artifact
from aegisflow.contracts.entities import ErrorKind
from aegisflow.db import tables as t
from aegisflow.design.baselines import insert_baseline, prepare_baseline
from aegisflow.design.checks import run_design_check
from aegisflow.design.errors import DesignRejected
from aegisflow.design.prototype import prototype_commit
from aegisflow.design.ui_config import load_ui
from aegisflow.execution.adapter import StageInput, StageResult
from aegisflow.execution.stage_context import lease_of
from aegisflow.execution.stage_runtime import (
    safe_detail,
    stage_environment,
)
from aegisflow.orchestration.claim import fence
from aegisflow.orchestration.outputs import file_name
from aegisflow.orchestration.registry import Registry
from aegisflow.runtime.docker import Docker
from aegisflow.settings import Settings


def run_design_stage(
    engine: Engine,
    store: BlobStore,
    settings: Settings,
    registry: Registry,
    context_config: ContextConfig,
    *,
    root: Path,
    docker: Docker | None,
    design_check=run_design_check,
    stage_input: StageInput,
    output_dir: Path,
    stop,
    clone: Path,
) -> StageResult:
    """Kiểm tra patch đã duyệt và chỉ ghi baseline khi lease còn hiệu lực."""
    prototype_item = stage_input.artifacts.get("prototype")
    plan_item = stage_input.artifacts.get("plan")
    if not prototype_item or not plan_item:
        return StageResult(error_kind=ErrorKind.ARTIFACT_INVALID, model_called=False)
    try:
        prototype = parse_artifact("prototype", prototype_item.content)
        plan = parse_artifact("plan", plan_item.content)
    except (ValueError, TypeError):
        return StageResult(error_kind=ErrorKind.ARTIFACT_INVALID, model_called=False)
    if not isinstance(prototype, Prototype) or not isinstance(plan, Plan):
        return StageResult(error_kind=ErrorKind.ARTIFACT_INVALID, model_called=False)
    prototype_stages = tuple(
        identifier
        for identifier, definition in registry.stages.items()
        if any(output.name == "patch" for output in definition.outputs)
        and any(output.name == "prototype" for output in definition.outputs)
    )
    if len(prototype_stages) != 1:
        return StageResult(error_kind=ErrorKind.ARTIFACT_INVALID, model_called=False)
    with engine.connect() as conn:
        patch_row = conn.execute(
            select(t.artifact.c.blob_sha256, t.artifact.c.created_at)
            .join(
                t.stage_run,
                (t.stage_run.c.project_id == t.artifact.c.project_id)
                & (t.stage_run.c.id == t.artifact.c.stage_run_id),
            )
            .where(
                t.artifact.c.project_id == stage_input.project_id,
                t.artifact.c.request_id == stage_input.request_id,
                t.artifact.c.kind == "patch",
                t.artifact.c.sha256 == prototype.patch_sha256,
                t.stage_run.c.stage_id == prototype_stages[0],
                t.stage_run.c.status == "succeeded",
                t.stage_run.c.reason.is_distinct_from("superseded"),
            )
            .order_by(t.artifact.c.revision.desc())
            .limit(1)
        ).first()
    if patch_row is None:
        return StageResult(error_kind=ErrorKind.ARTIFACT_INVALID, model_called=False)
    with store.open(patch_row.blob_sha256) as handle:
        patch = handle.read()
    if hashlib.sha256(patch).hexdigest() != prototype.patch_sha256:
        return StageResult(error_kind=ErrorKind.ARTIFACT_INVALID, model_called=False)
    try:
        commit_sha, _ = prototype_commit(
            clone, stage_input.base_sha, patch, request_id=stage_input.request_id, at=patch_row.created_at
        )
    except DesignRejected as error:
        safe_detail(error.code)
        return StageResult(error_kind=ErrorKind.ARTIFACT_INVALID, model_called=False)
    environment = stage_environment(
        engine,
        settings,
        context_config,
        root=root,
        docker=docker,
        clone=clone,
        stage_input=stage_input,
        ui_loader=load_ui,
        pack_builder=build_pack,
    )
    if environment is None:
        return StageResult(error_kind=ErrorKind.ENVIRONMENT_MISSING, model_called=False)
    config, tools, pack, grant, install = environment
    outcome = design_check(
        docker=docker,
        clone=clone,
        base_sha=stage_input.base_sha,
        commit_sha=commit_sha,
        patch=patch,
        prototype=prototype,
        plan=plan,
        pack=pack,
        workflow=stage_input.workflow,
        config=config,
        tools=tools,
        install=install,
        grant=grant,
        stop=stop,
    )
    detail = outcome.outcome.detail
    safe_detail(detail)
    if outcome.outcome.outputs and set(outcome.outcome.outputs) != {"design_check.json", "screenshots"}:
        return StageResult(error_kind=ErrorKind.ARTIFACT_INVALID, model_called=False)
    baseline_digest = None
    if outcome.check is not None and outcome.check.passed and outcome.environment is not None:
        try:
            prepared = prepare_baseline(
                store,
                source="design",
                base_sha=stage_input.base_sha,
                environment=outcome.environment,
                images=outcome.images,
            )
            with engine.begin() as conn:
                if fence(conn, lease_of(stage_input)) is None:
                    return StageResult(error_kind=ErrorKind.STALE_REVISION, model_called=False)
                baseline_digest = insert_baseline(
                    conn, prepared, project_id=stage_input.project_id, request_id=stage_input.request_id
                ).digest
        except DesignRejected as error:
            safe_detail(error.code)
            return StageResult(error_kind=ErrorKind.ARTIFACT_INVALID, model_called=False)
    for name, content in outcome.outcome.outputs.items():
        if name == "design_check.json" and baseline_digest is not None:
            check = DesignCheck.model_validate_json(content).model_copy(
                update={"baseline_digest": baseline_digest}
            )
            content = check.model_dump_json().encode()
        (output_dir / file_name(name.removesuffix(".json"))).write_bytes(content)
    return StageResult(
        head_sha=outcome.outcome.head_sha, error_kind=outcome.outcome.error_kind, model_called=False
    )
