"""Nạp bộ ảnh chuẩn do chủ sở hữu cung cấp cho một request còn là bản nháp."""

import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from sqlalchemy import Engine, insert, select

from aegisflow.api.blobs import BlobStore, lock_blobs
from aegisflow.db import tables as t
from aegisflow.delivery.git import run_git
from aegisflow.design.baselines import capture_environment, insert_baseline, prepare_baseline
from aegisflow.design.browser import _read
from aegisflow.design.browser_image import BrowserImage, BrowserTools, browser_image
from aegisflow.design.errors import DesignRejected
from aegisflow.design.keys import comparison_key, fixture_version
from aegisflow.design.ui_config import load_ui
from aegisflow.execution.stage_context import find_clone
from aegisflow.orchestration.registry import Registry, load_registry
from aegisflow.runtime.docker import Docker
from aegisflow.settings import Settings


def read_manifest(folder: Path) -> tuple[dict[str, str], ...]:
    try:
        raw = _read(folder, "baseline.json", 256 * 1024)
        entries = json.loads(raw)
        if not isinstance(entries, list) or not entries:
            raise ValueError
        if len(entries) > 64:
            raise DesignRejected("ui_matrix_too_large")
        keys: set[tuple[str, str, str]] = set()
        for entry in entries:
            if not isinstance(entry, dict) or set(entry) != {"file", "route", "state", "viewport"}:
                raise ValueError
            if any(not isinstance(value, str) or not value for value in entry.values()):
                raise ValueError
            name = entry["file"]
            if name in (".", "..") or "/" in name or "\\" in name or "\0" in name:
                raise ValueError
            if not entry["route"].startswith("/"):
                raise ValueError
            key = (entry["route"], entry["state"], entry["viewport"])
            if key in keys:
                raise ValueError
            keys.add(key)
        return tuple(entries)
    except DesignRejected:
        raise
    except (OSError, ValueError, TypeError, UnicodeDecodeError):
        raise DesignRejected("baseline_manifest_invalid") from None


def _check(row, registry: Registry) -> None:
    if row is None:
        raise DesignRejected("baseline_request_missing")
    if (
        not row.draft
        or row.status != "planning"
        or not row.has_approved_baseline
        or not row.touches_ui
        or registry.workflows[row.workflow].baseline_from_base
    ):
        raise DesignRejected("baseline_request_invalid")


def import_baseline(
    engine: Engine,
    store: BlobStore,
    settings: Settings,
    *,
    root: Path,
    docker: Docker | None,
    project_id: str,
    request_key: str,
    folder: Path,
    now: datetime | None = None,
    browser_image: Callable[[Docker, BrowserTools], BrowserImage] = browser_image,
) -> tuple[str, int]:
    """Nạp bộ ảnh bất biến, kiểm lại bản nháp trước khi ghi."""
    registry = load_registry(root)
    query = select(t.request).where(t.request.c.project_id == project_id, t.request.c.key == request_key)
    with engine.connect() as conn:
        row = conn.execute(query).first()
        _check(row, registry)
        binding = conn.execute(
            select(t.repository_binding).where(
                t.repository_binding.c.project_id == project_id,
                t.repository_binding.c.archived_at.is_(None),
            )
        ).first()
    assert row is not None
    entries = read_manifest(folder)
    if binding is None:
        raise DesignRejected("no_binding")
    try:
        config = load_ui(root, binding.id)
        tools = settings.browser_tools()
    except (ValueError, OSError):
        raise DesignRejected("ui_config_unavailable") from None
    if config is None:
        raise DesignRejected("no_ui_config")
    if docker is None:
        raise DesignRejected("no_docker")
    if tools is None:
        raise DesignRejected("no_tools")
    images = {}
    for entry in entries:
        state = config.states.get(entry["state"])
        if state is None:
            raise DesignRejected("ui_state_unknown")
        try:
            key = comparison_key(
                entry["route"],
                entry["state"],
                entry["viewport"],
                config.locale,
                config.theme,
                fixture_version(state),
            )
        except ValueError:
            raise DesignRejected("baseline_key_invalid") from None
        try:
            images[key] = _read(folder, entry["file"], 8 * 1024 * 1024)
        except (OSError, ValueError):
            raise DesignRejected("baseline_image_invalid") from None
    environment = capture_environment(browser_image(docker, tools), config)
    with engine.connect() as conn:
        clone = find_clone(conn, project_id, row.id, settings.data_dir)
    if clone is None:
        raise DesignRejected("clone_required")
    try:
        base = (
            run_git(
                clone,
                "rev-parse",
                "--verify",
                f"refs/heads/{binding.default_branch}^{{commit}}",
                max_bytes=128,
            )
            .decode("ascii")
            .strip()
        )
    except (ValueError, OSError):
        raise DesignRejected("baseline_base_unavailable") from None
    with engine.begin() as conn:
        # Khóa blob trước khi ghi file; chưa giữ khóa hàng nào.
        lock_blobs(conn, shared=True)
        prepared = prepare_baseline(
            store, source="provided", base_sha=base, environment=environment, images=images
        )
        current = conn.execute(query.with_for_update()).first()
        _check(current, registry)
        if current is None or current.revision != row.revision:
            raise DesignRejected("baseline_request_invalid")
        previous = (
            conn.execute(
                select(t.ui_baseline.c.digest)
                .where(
                    t.ui_baseline.c.project_id == project_id,
                    t.ui_baseline.c.request_id == row.id,
                    t.ui_baseline.c.source == "provided",
                )
                .order_by(t.ui_baseline.c.created_at.desc(), t.ui_baseline.c.id.desc())
            )
            .scalars()
            .all()
        )
        if prepared.digest in previous:
            if previous[0] != prepared.digest:
                raise DesignRejected("baseline_superseded")
            return prepared.digest, len(prepared.images)
        baseline = insert_baseline(conn, prepared, project_id=project_id, request_id=row.id)
        conn.execute(
            insert(t.audit_log).values(
                project_id=project_id,
                action="baseline.import",
                detail={"digest": baseline.digest, "images": len(baseline.images)},
                **({"at": now} if now is not None else {}),
            )
        )
    return baseline.digest, len(baseline.images)
