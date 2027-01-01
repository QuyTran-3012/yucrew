"""Timer work for backup inventory, estimates and command execution."""

import json
import logging
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, select

from aegisflow.admin.backup import list_backups, verify_backup
from aegisflow.api.blobs import blob_references
from aegisflow.db.tables import system_status
from aegisflow.ops import store
from aegisflow.ops.storage import database_bytes

_LOG = logging.getLogger(__name__)


def read_backup_index(target: Path, previous: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Read manifests only; bundle content checks are an explicit backup_check action."""
    cached = {item.get("name"): item for item in (previous or []) if isinstance(item, dict)}
    entries: list[dict[str, Any]] = []
    for bundle in list_backups(target):
        try:
            manifest = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))
            created = manifest["created_at"]
            size = int(manifest["dump_size"]) + sum(int(item["size_bytes"]) for item in manifest["artifacts"])
            schema = str(manifest["schema_revision"])
            version = manifest.get("product_version")
            entries.append(
                {
                    "name": bundle.name,
                    "createdAt": created,
                    "sizeBytes": size,
                    "schemaRevision": schema,
                    "productVersion": version if isinstance(version, str) else None,
                    "result": cached.get(bundle.name, {}).get("result", "unchecked"),
                    "checkedAt": cached.get(bundle.name, {}).get("checkedAt"),
                    "reason": cached.get(bundle.name, {}).get("reason"),
                }
            )
        except (OSError, UnicodeError, ValueError, TypeError, KeyError):
            old = cached.get(bundle.name, {})
            entries.append(
                {
                    "name": bundle.name,
                    "createdAt": None,
                    "sizeBytes": None,
                    "schemaRevision": None,
                    "productVersion": None,
                    "result": old.get("result", "unchecked"),
                    "checkedAt": old.get("checkedAt"),
                    "reason": old.get("reason"),
                }
            )
    return entries


def write_backup_report(
    engine: Engine,
    entries: list[dict[str, Any]],
    free_bytes: int | None,
    estimate_bytes: int | None,
    now: datetime,
    *,
    busy: bool = False,
) -> None:
    backup = {
        "backups": entries,
        "freeBytes": free_bytes,
        "estimateBytes": estimate_bytes,
        "seenAt": now.isoformat(),
        "busy": busy,
    }
    with engine.begin() as conn:
        store.write_backup_status(conn, backup, now)


def set_busy(engine: Engine, now: datetime, busy: bool) -> None:
    with engine.begin() as conn:
        row = conn.execute(select(system_status).with_for_update()).mappings().one_or_none()
        if row is None:
            return
        backup = dict(row["report"].get("backup") or {})
        backup["busy"] = busy
        backup["seenAt"] = now.isoformat()
        backup.setdefault("backups", [])
        backup.setdefault("freeBytes", None)
        backup.setdefault("estimateBytes", None)
        store.write_backup_status(conn, backup, now)


def current_inventory(target: Path, engine: Engine, previous: list[dict[str, Any]] | None = None):
    entries = read_backup_index(target, previous)
    estimate: int | None
    free: int | None
    try:
        with engine.connect() as conn:
            refs = blob_references(conn)
        unique: dict[str, int] = {}
        for ref in refs:
            digest = ref["blob_sha256"]
            size = ref["size_bytes"]
            if digest not in unique:
                if size is None:
                    raise ValueError("backup blob size unavailable")
                unique[digest] = int(size)
        estimate = database_bytes(engine) + sum(unique.values())
    except Exception:
        estimate = None
    try:
        free = shutil.disk_usage(target if target.exists() else target.parent).free
    except OSError:
        free = None
    return entries, free, estimate


def run_backup(
    target: Path, estimate_bytes: int | None, free_bytes: int | None
) -> tuple[str | None, dict[str, Any] | None]:
    if estimate_bytes is not None and free_bytes is not None and estimate_bytes > free_bytes:
        return "backup_no_space", {"estimateBytes": estimate_bytes, "freeBytes": free_bytes}
    args = (sys.executable, "-m", "aegisflow.admin.cli", "backup", "--target", str(target))
    try:
        result = subprocess.run(
            args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, check=False
        )
    except OSError:
        return "backup_failed", None
    if result.returncode:
        return "backup_failed", None
    bundle = Path(result.stdout.strip()).name if isinstance(result.stdout, str) else None
    return None, {"copied": "database_dump_and_unique_referenced_blobs", "bundle": bundle or None}


def record_backup_success(
    entries: list[dict[str, Any]], output: dict[str, Any] | None, now: datetime
) -> None:
    """Record the verification already performed by the successful backup CLI."""
    bundle = output.get("bundle") if isinstance(output, dict) else None
    if not isinstance(bundle, str) or not bundle.strip():
        return
    name = Path(bundle.strip()).name
    for entry in entries:
        if entry.get("name") == name:
            entry["result"] = "ok"
            entry["checkedAt"] = now.isoformat()
            entry["reason"] = None
            return


def run_backup_check(target: Path) -> tuple[str | None, dict[str, Any] | None]:
    checked = 0
    failed = 0
    for bundle in list_backups(target):
        try:
            checked += 1
            failed += int(not verify_backup(bundle).ok)
        except Exception:
            failed += 1
            _LOG.warning("timer backup_check_failed")
    return ("backup_check_failed" if failed else None, {"checked": checked})


def checked_inventory(
    target: Path, previous: list[dict[str, Any]] | None, now: datetime
) -> tuple[str | None, list[dict[str, Any]]]:
    entries = read_backup_index(target, previous)
    failed = False
    for entry in entries:
        bundle = target / str(entry["name"])
        try:
            report = verify_backup(bundle)
            entry["result"] = "ok" if report.ok else "failed"
            entry["reason"] = None if report.ok else "backup_check_failed"
        except Exception:
            entry["result"] = "failed"
            entry["reason"] = "backup_check_failed"
            _LOG.warning("timer backup_check_failed")
        entry["checkedAt"] = now.isoformat()
        failed = failed or entry["result"] != "ok"
    return ("backup_check_failed" if failed else None), entries


def execute(action: str, target: Path, engine: Engine) -> tuple[str | None, dict[str, Any] | None]:
    if action == "backup":
        _, free, estimate = current_inventory(target, engine)
        return run_backup(target, estimate, free)
    if action == "backup_check":
        return run_backup_check(target)
    return "not_supported", None
