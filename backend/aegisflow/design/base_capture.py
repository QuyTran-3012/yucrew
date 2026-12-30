"""Chụp hai lần bộ ảnh chuẩn trên commit gốc."""

import hashlib
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from aegisflow.contracts.entities import ErrorKind
from aegisflow.design.app_server import node_image
from aegisflow.design.baselines import CaptureEnvironment, capture_environment
from aegisflow.design.browser import Visit
from aegisflow.design.browser import visit as default_visit
from aegisflow.design.browser_image import browser_image
from aegisflow.design.bundle import prepare_design
from aegisflow.design.errors import DesignRejected
from aegisflow.design.shared_run import cleanup_snapshots, snapshot_commit
from aegisflow.design.shared_run import remove_snapshot as remove_snapshot_default
from aegisflow.design.verdict import behaviour_steps, visit_problem
from aegisflow.execution.adapter import AdapterStopped
from aegisflow.runtime.dependencies import DependenciesRejected
from aegisflow.runtime.sandbox import Limits


@dataclass(frozen=True)
class BaseCapture:
    images: Mapping[str, bytes]
    environment: CaptureEnvironment | None
    error_kind: ErrorKind | None
    detail: str | None


def run_base_capture(
    *,
    docker,
    clone,
    base_sha,
    plan,
    pack,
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
    packer=None,
    app_image=node_image,
    behaviours=behaviour_steps,
) -> BaseCapture:
    """Chụp từng khóa hai lần từ hai snapshot mới và dọn mọi snapshot."""
    end = time.monotonic() + deadline_s
    snapshots, temporaries = [], []
    remover = remove_snapshot or (lambda item: remove_snapshot_default(docker, item))

    def remaining():
        if stop():
            raise AdapterStopped()
        seconds = end - time.monotonic()
        if seconds <= 0:
            raise DesignRejected("browser_timeout")
        return seconds

    def failure(detail: str) -> BaseCapture:
        return BaseCapture({}, None, ErrorKind.ENVIRONMENT_MISSING, detail)

    try:
        remaining()
        try:
            bundle = prepare(plan, pack, config, workflow="refactor", dropped_tasks=(), provided=frozenset())
        except DesignRejected as exc:
            if exc.code == "ui_not_planned":
                return BaseCapture({}, None, ErrorKind.ARTIFACT_INVALID, "ui_not_planned")
            return failure(exc.code)
        if not bundle.keys:
            return BaseCapture({}, None, ErrorKind.ARTIFACT_INVALID, "ui_not_planned")
        browser = image(docker, tools)
        captures: list[tuple[Visit, ...]] = []
        findings = 0
        for _ in range(2):
            remaining()
            item, temporary = snapshot(docker, Path(clone), base_sha, grant, deadline_s=remaining())
            snapshots.append(item)
            temporaries.append(temporary)
            try:
                installed = install(docker, item, deadline_s=remaining())
            except (DesignRejected, DependenciesRejected) as exc:
                return failure(
                    "base_app_broken"
                    if exc.code in ("app_build_failed", "app_not_ready", "app_exited")
                    else exc.code
                )
            remaining()
            try:
                visits = visit(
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
            except (DesignRejected, DependenciesRejected) as exc:
                return failure(
                    exc.code
                    if exc.code in ("browser_timeout", "browser_result_invalid")
                    else "base_app_broken"
                )
            by_key = {entry.key: entry for entry in visits}
            missing = sum(key not in by_key for key in bundle.keys)
            if missing:
                return failure(f"base_not_ready:{missing}")
            not_ready = sum(visit_problem(by_key[key]) is not None for key in bundle.keys)
            if not_ready:
                return failure(f"base_not_ready:{not_ready}")
            findings += sum(len(v.console_errors) + len(v.request_errors) + len(v.axe) for v in visits)
            captures.append(tuple(by_key[key] for key in bundle.keys))
        changed = sum(
            hashlib.sha256(first.screenshot or b"").digest()
            != hashlib.sha256(second.screenshot or b"").digest()
            for first, second in zip(captures[0], captures[1], strict=True)
        )
        if changed:
            return failure(f"capture_unstable:{changed}")
        remaining()
        environment = capture_environment(browser, config)
        return BaseCapture(
            {entry.key: entry.screenshot for entry in captures[0] if entry.screenshot is not None},
            environment,
            None,
            f"base_findings:{findings}" if findings else None,
        )
    except (DesignRejected, DependenciesRejected) as exc:
        return failure(exc.code)
    finally:
        cleanup_snapshots(snapshots, temporaries, remover)
