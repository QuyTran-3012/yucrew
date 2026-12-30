"""Chia sẻ thiết lập an toàn giữa các bước giao diện."""

import logging
import re

from sqlalchemy import select

from aegisflow.context.config import ContextConfig
from aegisflow.context.pack import build_pack
from aegisflow.context.projection import mask_secrets
from aegisflow.context.source_tree import SourceTree
from aegisflow.contracts.artifacts import ContextPack
from aegisflow.db import tables as t
from aegisflow.design.errors import DesignRejected
from aegisflow.design.ui_config import load_ui
from aegisflow.runtime.dependencies import NPM_REGISTRY, install_dependencies
from aegisflow.runtime.network import NetworkPool
from aegisflow.runtime.sandbox import Grant, Limits
from aegisflow.settings import Settings

log = logging.getLogger(__name__)


def stage_environment(
    engine,
    settings,
    context_config: ContextConfig,
    *,
    root,
    docker,
    clone,
    stage_input,
    ui_loader=load_ui,
    pack_builder=build_pack,
):
    with engine.connect() as conn:
        binding = conn.execute(
            select(t.repository_binding.c.id).where(
                t.repository_binding.c.project_id == stage_input.project_id,
                t.repository_binding.c.archived_at.is_(None),
            )
        ).scalar_one_or_none()
    if binding is None:
        safe_detail("repository_binding_missing")
        return None
    try:
        config = ui_loader(root, binding)
    except DesignRejected as error:
        safe_detail(error.code)
        return None
    tools = settings.browser_tools()
    if config is None:
        safe_detail("ui_config_missing")
        return None
    if docker is None:
        safe_detail("docker_missing")
        return None
    if tools is None:
        safe_detail("browser_tools_missing")
        return None
    pack = pack_builder(SourceTree(clone, stage_input.base_sha), context_config.digest)
    if not isinstance(pack, ContextPack):
        safe_detail("context_pack_invalid")
        return None
    grant = Grant(
        install_id=docker.install_id,
        attempt_id=stage_input.attempt_id,
        request_id=stage_input.request_id,
        generation=stage_input.generation,
        policy_epoch=stage_input.policy_epoch,
        writable=False,
    )

    install = dependencies_installer(
        settings,
        stage_input.request_id,
        **({"fresh": True} if stage_input.fresh_environment else {}),
    )

    return config, tools, pack, grant, install


def safe_detail(detail: str | None) -> None:
    if detail and re.fullmatch(r"[a-z][a-z0-9_:.-]{0,100}", detail):
        if mask_secrets(detail.encode()) == detail.encode():
            log.info("system_stage %s", detail)


def dependencies_installer(
    settings: Settings, request_id: str, installer=install_dependencies, *, fresh: bool = False
):
    def install(docker, snapshot, *, deadline_s):
        return installer(
            docker,
            snapshot,
            enabled=settings.dependencies == "on",
            request_id=request_id,
            registry=NPM_REGISTRY,
            pool=NetworkPool(),
            limits=Limits(),
            deadline_s=deadline_s,
            **({"fresh": True} if fresh else {}),
        )

    return install
