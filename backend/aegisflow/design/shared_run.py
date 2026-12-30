"""Các bước dựng snapshot và dọn tài nguyên dùng chung."""

import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from aegisflow.context.source_tree import SourceTree
from aegisflow.design.browser import Visit
from aegisflow.design.browser_image import BrowserImage
from aegisflow.design.errors import DesignRejected
from aegisflow.runtime.checkout import checkout
from aegisflow.runtime.dependencies import DependenciesRejected
from aegisflow.runtime.sandbox import Snapshot
from aegisflow.runtime.tree import import_tree


@dataclass(frozen=True)
class SharedVisitRun:
    visits: tuple[Visit, ...] | None
    browser: BrowserImage | None
    code: str | None
    environment_missing: bool
    detail: str = ""


def snapshot_commit(docker, clone: Path, sha: str, grant, *, deadline_s: float):
    temporary = tempfile.TemporaryDirectory(prefix="design-run-")
    try:
        checkout(SourceTree(clone, sha), Path(temporary.name))
        return import_tree(docker, Path(temporary.name), grant, timeout=deadline_s), temporary
    except BaseException:
        temporary.cleanup()
        raise


def remove_snapshot(docker, snapshot: Snapshot) -> None:
    if snapshot.volume in docker.owned("volume"):
        docker.run("volume", "rm", snapshot.volume, check=False)


def cleanup_snapshots(snapshots, temporaries, remover) -> None:
    cleanup_error = None
    for item, temporary in zip(reversed(snapshots), reversed(temporaries), strict=True):
        try:
            remover(item)
        except Exception as exc:
            cleanup_error = cleanup_error or exc
        finally:
            try:
                temporary.cleanup()
            except Exception as exc:
                cleanup_error = cleanup_error or exc
    if cleanup_error is not None:
        raise cleanup_error


def run_shared_visit(
    *,
    docker,
    clone,
    base_sha,
    head_sha,
    grant,
    bundle,
    install,
    image: Callable[[object], BrowserImage],
    run_visit,
    remaining: Callable[[], float],
    snapshot=snapshot_commit,
    remove=None,
) -> SharedVisitRun:
    """Dựng, cài gói, mở trình duyệt, đối chiếu ứng dụng gốc và dọn snapshot."""
    snapshots = []
    temporaries = []
    remover = remove or (lambda item: remove_snapshot(docker, item))

    def take(sha):
        remaining()
        item, temporary = snapshot(docker, Path(clone), sha, grant, deadline_s=remaining())
        snapshots.append(item)
        temporaries.append(temporary)
        return item

    try:
        current = take(head_sha)
        remaining()
        try:
            installed = install(docker, current, deadline_s=remaining())
        except (DesignRejected, DependenciesRejected) as exc:
            return SharedVisitRun(None, None, exc.code, True)
        remaining()
        browser = image(docker)
        try:
            return SharedVisitRun(run_visit(current, bundle, browser, installed), browser, None, False)
        except DesignRejected as exc:
            if exc.code not in ("app_build_failed", "app_not_ready", "app_exited"):
                return SharedVisitRun(
                    None, browser, exc.code, exc.code in ("browser_timeout", "browser_result_invalid")
                )
            try:
                base = take(base_sha)
                base_dependencies = install(docker, base, deadline_s=remaining())
                run_visit(base, bundle, browser, base_dependencies)
            except DependenciesRejected as base_exc:
                return SharedVisitRun(None, browser, base_exc.code, True)
            except DesignRejected as base_exc:
                if base_exc.code == exc.code:
                    return SharedVisitRun(None, browser, "base_app_broken", True)
                if base_exc.code in ("browser_timeout", "browser_result_invalid"):
                    return SharedVisitRun(None, browser, base_exc.code, True)
            return SharedVisitRun(None, browser, exc.code, False, exc.detail)
    finally:
        cleanup_snapshots(snapshots, temporaries, remover)
