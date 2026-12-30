"""Chạy kiểm tra thiết kế trên bản đã chọn."""

import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from aegisflow.contracts.artifacts import DesignCheck
from aegisflow.contracts.entities import ErrorKind
from aegisflow.design.app_server import node_image
from aegisflow.design.baselines import CaptureEnvironment, capture_environment
from aegisflow.design.browser import visit as default_visit
from aegisflow.design.browser_image import browser_image
from aegisflow.design.bundle import prepare_design
from aegisflow.design.errors import DesignRejected
from aegisflow.design.hardcoded import hardcoded_values
from aegisflow.design.prototype import prototype_problems
from aegisflow.design.shared_run import remove_snapshot as remove_snapshot_default
from aegisflow.design.shared_run import run_shared_visit, snapshot_commit
from aegisflow.design.shots import pack_shots
from aegisflow.design.verdict import behaviour_steps, design_check
from aegisflow.execution.adapter import AdapterStopped
from aegisflow.execution.checks import CheckOutcome
from aegisflow.runtime.dependencies import DependenciesRejected
from aegisflow.runtime.sandbox import Limits


@dataclass(frozen=True)
class DesignRun:
    outcome: CheckOutcome
    check: DesignCheck | None
    images: Mapping[str, bytes]
    environment: CaptureEnvironment | None


_snapshot_commit = snapshot_commit
_remove = remove_snapshot_default


def _failed(code: str | tuple[str, ...], packer=pack_shots) -> DesignRun:
    errors = (code,) if isinstance(code, str) else code
    check = DesignCheck(hardcoded_values=(), axe=(), console_errors=errors, screenshots=(), passed=False)
    return DesignRun(
        outcome=CheckOutcome(
            outputs={"design_check.json": check.model_dump_json().encode(), "screenshots": packer({})},
            head_sha=None,
            error_kind=None,
            detail=None,
        ),
        check=check,
        images={},
        environment=None,
    )


def _environment(code: str) -> DesignRun:
    return DesignRun(
        outcome=CheckOutcome(
            outputs={}, head_sha=None, error_kind=ErrorKind.ENVIRONMENT_MISSING, detail=code
        ),
        check=None,
        images={},
        environment=None,
    )


def run_design_check(
    *,
    docker,
    clone,
    base_sha,
    commit_sha,
    patch,
    prototype,
    plan,
    pack,
    workflow,
    config,
    tools,
    install,
    grant,
    stop,
    deadline_s=600,
    image=browser_image,
    visit=default_visit,
    prepare=prepare_design,
    snapshot=snapshot_commit,
    remove_snapshot=None,
    inspect_prototype=prototype_problems,
    hardcoded=hardcoded_values,
    verdict=design_check,
    packer=pack_shots,
    behaviours=behaviour_steps,
    app_image=node_image,
) -> DesignRun:
    end = time.monotonic() + deadline_s
    remover = remove_snapshot or (lambda item: remove_snapshot_default(docker, item))

    def remaining() -> float:
        if stop():
            raise AdapterStopped()
        value = end - time.monotonic()
        if value <= 0:
            raise DesignRejected("browser_timeout")
        return value

    def run_visit(item, bundle, browser, installed):
        remaining()
        return visit(
            docker,
            getattr(browser, "id", browser),
            config,
            bundle.keys,
            snapshot=item,
            app_image=app_image(docker),
            dependencies=installed,
            limits=Limits(),
            deadline_s=remaining(),
            steps=behaviours(config, bundle.keys),
            stop=stop,
        )

    try:
        remaining()
        if prototype.mode == "static_html":
            return _environment("static_html_unsupported")
        remaining()
        try:
            problems = inspect_prototype(Path(clone), base_sha, commit_sha, prototype, config)
        except DesignRejected as exc:
            return _failed(exc.code)
        if problems:
            return _failed(problems)
        remaining()
        try:
            bundle = prepare(plan, pack, config, workflow=workflow, dropped_tasks=(), provided=frozenset())
        except DesignRejected as exc:
            if exc.code in ("ui_matrix_too_large", "ui_key_invalid"):
                return _failed(exc.code)
            return _environment(exc.code)
        if bundle.mode == "none":
            return _failed("ui_not_planned", packer)
        shared = run_shared_visit(
            docker=docker,
            clone=clone,
            base_sha=base_sha,
            head_sha=commit_sha,
            grant=grant,
            bundle=bundle,
            install=install,
            image=lambda value: image(value, tools),
            run_visit=run_visit,
            remaining=remaining,
            snapshot=snapshot,
            remove=remover,
        )
        if shared.code is not None:
            return (
                _environment(shared.code)
                if shared.environment_missing
                else _failed((shared.code, shared.detail) if shared.detail else shared.code)
            )
        assert shared.browser is not None and shared.visits is not None
        browser, visits = shared.browser, shared.visits
        remaining()
        # File CSS chứa cả kiểu dáng nên không được miễn cả file: dòng khai biến CSS đã được bỏ qua.
        token_files = tuple(
            path
            for path in pack.design_system.token_sources
            if not path.lower().endswith((".css", ".scss", ".less"))
        )
        values = hardcoded(patch, token_files)
        remaining()
        check = verdict(visits, bundle.keys, hardcoded=values, config=config)
        images = {item.key: item.screenshot for item in visits if item.screenshot is not None}
        remaining()
        outputs = {
            "design_check.json": check.model_dump_json().encode(),
            "screenshots": packer(images),
        }
        return DesignRun(
            outcome=CheckOutcome(outputs=outputs, head_sha=commit_sha, error_kind=None, detail=None),
            check=check,
            images=images,
            environment=capture_environment(browser, config) if images else None,
        )
    except (DesignRejected, DependenciesRejected) as exc:
        return _environment(exc.code)
