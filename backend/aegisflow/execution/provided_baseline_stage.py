"""Gắn bộ ảnh chuẩn do chủ sở hữu cung cấp vào kế hoạch."""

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
from aegisflow.design.baselines import (
    capture_environment,
    comparable,
    load_baseline,
    missing_keys,
    read_image,
)
from aegisflow.design.browser_image import browser_image
from aegisflow.design.bundle import prepare_design
from aegisflow.design.errors import DesignRejected
from aegisflow.design.ui_config import load_ui
from aegisflow.execution.adapter import StageInput
from aegisflow.execution.stage_context import lease_of
from aegisflow.orchestration.claim import fence
from aegisflow.orchestration.outputs import file_name
from aegisflow.orchestration.registry import Registry
from aegisflow.runtime.docker import Docker
from aegisflow.settings import Settings

log = logging.getLogger(__name__)


def run_provided_baseline_stage(
    engine: Engine,
    store: BlobStore,
    settings: Settings,
    *,
    root: Path,
    docker: Docker | None,
    stage_input: StageInput,
    output_dir: Path,
    clone: Path,
    registry: Registry,
    context_config: ContextConfig,
) -> ErrorKind | None:
    """Kiểm bộ ảnh mới nhất đủ khóa và đúng môi trường, rồi ghi digest của nó vào kế hoạch."""
    plan_path = output_dir / file_name("plan")

    def reject(kind: ErrorKind, code: str | None = None) -> ErrorKind:
        if code:
            log.info("provided_baseline %s", code)
        plan_path.unlink(missing_ok=True)
        return kind

    try:
        try:
            plan = parse_artifact("plan", plan_path.read_bytes())
        except (OSError, ValueError, TypeError):
            return reject(ErrorKind.ARTIFACT_INVALID)
        if not isinstance(plan, Plan) or not stage_input.touches_ui:
            return reject(ErrorKind.ARTIFACT_INVALID)
        with engine.connect() as conn:
            binding = conn.scalar(
                select(t.repository_binding.c.id).where(
                    t.repository_binding.c.project_id == stage_input.project_id,
                    t.repository_binding.c.archived_at.is_(None),
                )
            )
            digest = conn.scalar(
                select(t.ui_baseline.c.digest)
                .where(
                    t.ui_baseline.c.project_id == stage_input.project_id,
                    t.ui_baseline.c.request_id == stage_input.request_id,
                    t.ui_baseline.c.source == "provided",
                )
                .order_by(t.ui_baseline.c.created_at.desc(), t.ui_baseline.c.id.desc())
                .limit(1)
            )
            baseline = (
                load_baseline(
                    conn, project_id=stage_input.project_id, request_id=stage_input.request_id, digest=digest
                )
                if digest
                else None
            )
        if baseline is None:
            raise DesignRejected("baseline_missing")
        if binding is None:
            raise DesignRejected("no_binding")
        if docker is None:
            raise DesignRejected("no_docker")
        try:
            config = load_ui(root, binding)
            tools = settings.browser_tools()
        except (ValueError, OSError):
            raise DesignRejected("ui_config_unavailable") from None
        if config is None:
            raise DesignRejected("no_ui_config")
        if tools is None:
            raise DesignRejected("no_tools")
        pack = build_pack(SourceTree(clone, stage_input.base_sha), context_config.digest)
        bundle = prepare_design(
            plan, pack, config, workflow=stage_input.workflow, dropped_tasks=(), provided=frozenset()
        )
        if not bundle.keys:
            raise DesignRejected("ui_not_planned")
        if not comparable(baseline, capture_environment(browser_image(docker, tools), config)):
            raise DesignRejected("baseline_environment_mismatch")
        if missing_keys(baseline, bundle.keys):
            raise DesignRejected("baseline_missing_key")
        for key in bundle.keys:
            read_image(store, baseline, key)
        with engine.begin() as conn:
            active = fence(conn, lease_of(stage_input))
        if active is None:
            return reject(ErrorKind.STALE_REVISION)
        completed = refresh_digest(
            "plan", plan.model_copy(update={"baseline_digest": baseline.digest}).model_dump(mode="json")
        )
        plan_path.write_bytes(serialize_completed_output("plan", completed))
        return None
    except DesignRejected as exc:
        return reject(ErrorKind.ENVIRONMENT_MISSING, exc.code)
    except (OSError, ValueError, TypeError):
        return reject(ErrorKind.ENVIRONMENT_MISSING, "baseline_corrupt")
    except BaseException:
        plan_path.unlink(missing_ok=True)
        raise
