"""Chuẩn bị workspace và thu thập patch."""

import tempfile
from pathlib import Path

from aegisflow.context.source_tree import SourceTree
from aegisflow.runtime.checkout import CheckoutReport, checkout
from aegisflow.runtime.diff import IGNORED, WorkDiff, compute_diff
from aegisflow.runtime.docker import Docker
from aegisflow.runtime.sandbox import Grant, Snapshot
from aegisflow.runtime.tree import export_tree, import_tree


def prepare_workspace(
    docker: Docker, grant: Grant, tree: SourceTree, base_dir: Path, *, work: SourceTree | None = None
) -> tuple[Snapshot, CheckoutReport]:
    report = checkout(tree, base_dir, preserve_links=True)
    skipped_links = tuple(path for path, reason in report.skipped if reason == "symlink")
    if work is None:
        snapshot = import_tree(docker, base_dir, grant)
        return (
            snapshot.model_copy(update={"skipped_links": skipped_links}) if skipped_links else snapshot
        ), report
    with tempfile.TemporaryDirectory(prefix="aegisflow-work-") as temporary:
        directory = Path(temporary)
        checkout(work, directory, preserve_links=True)
        snapshot = import_tree(docker, directory, grant)
        return (
            snapshot.model_copy(update={"skipped_links": skipped_links}) if skipped_links else snapshot
        ), report


def collect_diff(
    docker: Docker,
    snapshot: Snapshot,
    base_dir: Path,
    *,
    allowed_files: tuple[str, ...],
    timeout: float = 600,
) -> WorkDiff:
    with tempfile.TemporaryDirectory(prefix="aegisflow-diff-") as temporary:
        target = Path(temporary)
        links: dict[str, str] = {}
        export_tree(
            docker, snapshot, target, max_bytes=2 * 1024**3, max_files=200_000, timeout=timeout, links=links
        )
        return compute_diff(
            base_dir,
            target,
            allowed_files=allowed_files,
            ignored=IGNORED,
            links=links,
            skipped_links=snapshot.skipped_links,
        )
