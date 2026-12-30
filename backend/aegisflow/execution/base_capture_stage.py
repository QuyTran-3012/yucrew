"""Gắn bộ ảnh chuẩn của commit gốc vào kế hoạch refactor."""

import logging
from pathlib import Path

from sqlalchemy import Engine, select

from aegisflow.api.blobs import BlobStore
from aegisflow.context.config import ContextConfig
from aegisflow.context.outputs import refresh_digest, serialize_completed_output
from aegisflow.context.pack import build_pack
from aegisflow.context.source_tree import SourceTree
from aegisflow.contracts.artifacts import Plan, parse_artifact
from aegisflow.contracts.entities import ErrorKind
from aegisflow.db import tables as t
from aegisflow.design.base_capture import run_base_capture
from aegisflow.design.baselines import insert_baseline, prepare_baseline
from aegisflow.design.errors import DesignRejected
from aegisflow.design.ui_config import load_ui
from aegisflow.execution.adapter import StageInput
from aegisflow.execution.stage_context import lease_of
from aegisflow.execution.stage_runtime import dependencies_installer
from aegisflow.orchestration.claim import fence
from aegisflow.orchestration.outputs import file_name
from aegisflow.orchestration.registry import Registry
from aegisflow.runtime.docker import Docker
from aegisflow.runtime.sandbox import Grant
from aegisflow.settings import Settings

log = logging.getLogger(__name__)


def run_base_capture_stage(
    engine: Engine,
    store: BlobStore,
    settings: Settings,
    *,
    root: Path,
    docker: Docker | None,
    stage_input: StageInput,
    output_dir: Path,
    stop,
    clone: Path,
    registry: Registry,
    context_config: ContextConfig,
    deadline_s: float = 900,
    capture=run_base_capture,
) -> ErrorKind | None:
    """Lưu baseline bất biến và hoàn tất digest kế hoạch dưới hàng rào lease."""
    plan_path = output_dir / file_name("plan")

    try:

        def reject(kind: ErrorKind) -> ErrorKind:
            plan_path.unlink(missing_ok=True)
            return kind

        if deadline_s <= 0:
            log.info("base_capture browser_timeout")
            return reject(ErrorKind.ENVIRONMENT_MISSING)
        try:
            plan = parse_artifact("plan", plan_path.read_bytes())
        except (OSError, ValueError, TypeError):
            return reject(ErrorKind.ARTIFACT_INVALID)
        if not isinstance(plan, Plan) or not stage_input.touches_ui:
            return reject(ErrorKind.ARTIFACT_INVALID)
        with engine.connect() as conn:
            binding = conn.execute(
                select(t.repository_binding.c.id).where(
                    t.repository_binding.c.project_id == stage_input.project_id,
                    t.repository_binding.c.archived_at.is_(None),
                )
            ).scalar_one_or_none()
        if binding is None:
            log.info("base_capture no_binding")
            return reject(ErrorKind.ENVIRONMENT_MISSING)
        if docker is None:
            log.info("base_capture no_docker")
            return reject(ErrorKind.ENVIRONMENT_MISSING)
        try:
            config = load_ui(root, binding)
            tools = settings.browser_tools()
        except (ValueError, OSError) as exc:
            log.info("base_capture ui_config_unavailable:%s", type(exc).__name__)
            return reject(ErrorKind.ENVIRONMENT_MISSING)
        if config is None:
            log.info("base_capture no_ui_config")
            return reject(ErrorKind.ENVIRONMENT_MISSING)
        if tools is None:
            log.info("base_capture no_tools")
            return reject(ErrorKind.ENVIRONMENT_MISSING)
        pack = build_pack(SourceTree(clone, stage_input.base_sha), context_config.digest)
        grant = Grant(
            install_id=docker.install_id,
            attempt_id=stage_input.attempt_id,
            request_id=stage_input.request_id,
            generation=stage_input.generation,
            policy_epoch=stage_input.policy_epoch,
            writable=False,
        )
        result = capture(
            docker=docker,
            clone=clone,
            base_sha=stage_input.base_sha,
            plan=plan,
            pack=pack,
            config=config,
            tools=tools,
            install=dependencies_installer(
                settings,
                stage_input.request_id,
                **({"fresh": True} if stage_input.fresh_environment else {}),
            ),
            grant=grant,
            stop=stop,
            deadline_s=deadline_s,
        )
        if result.error_kind is not None or result.environment is None or not result.images:
            if result.detail:
                log.info("base_capture %s", result.detail)
            return reject(result.error_kind or ErrorKind.ENVIRONMENT_MISSING)
        try:
            prepared = prepare_baseline(
                store,
                source="base",
                base_sha=stage_input.base_sha,
                environment=result.environment,
                images=result.images,
            )
            with engine.begin() as conn:
                active = fence(conn, lease_of(stage_input))
                baseline = (
                    insert_baseline(
                        conn,
                        prepared,
                        project_id=stage_input.project_id,
                        request_id=stage_input.request_id,
                    )
                    if active is not None
                    else None
                )
            if baseline is None:
                return reject(ErrorKind.STALE_REVISION)
            completed = refresh_digest(
                "plan", plan.model_copy(update={"baseline_digest": baseline.digest}).model_dump(mode="json")
            )
            plan_path.write_bytes(serialize_completed_output("plan", completed))
        except Exception as exc:  # lỗi lưu trữ không phải lỗi của người lập kế hoạch
            log.info(
                "base_capture environment_failure:%s",
                exc.code if isinstance(exc, DesignRejected) else type(exc).__name__,
            )
            return reject(ErrorKind.ENVIRONMENT_MISSING)
        if result.detail:
            log.info("base_capture %s", result.detail)
        return None
    except BaseException:
        plan_path.unlink(missing_ok=True)
        raise
