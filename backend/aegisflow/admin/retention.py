"""Dọn dữ liệu hết hạn theo từng giao dịch."""

import os
import stat
from datetime import datetime, timedelta

from sqlalchemy import delete, select, tuple_
from sqlalchemy.engine import Engine

from aegisflow.api.blobs import BlobStore, collect_orphans
from aegisflow.api.stream import prune_events
from aegisflow.db.tables import approval, artifact, design_revision, plan, request
from aegisflow.settings import Settings


def _references(content: object) -> set[str]:
    if not isinstance(content, dict):
        return set()
    result = {
        value
        for key in ("verify_id", "security_id", "review_id", "browser_qa_id")
        if isinstance((value := content.get(key)), str)
    }
    criteria = content.get("criteria")
    if isinstance(criteria, list):
        for item in criteria:
            if isinstance(item, dict) and isinstance(item.get("artifact_ids"), list):
                result.update(value for value in item["artifact_ids"] if isinstance(value, str))
    return result


def run_retention(engine: Engine, settings: Settings, *, now: datetime) -> dict[str, int | bool]:
    from aegisflow.admin.graph_retention import collect_graphs

    collect_graphs(engine, settings.data_dir)
    with engine.begin() as conn:
        events = prune_events(conn, keep_days=30, now=now)
    deleted = 0
    with engine.begin() as conn:
        cursor = None
        while True:
            query = (
                select(request.c.project_id, request.c.id)
                .where(
                    request.c.status.in_(("merged", "cancelled")),
                    request.c.updated_at < now - timedelta(days=90),
                )
                .order_by(request.c.project_id, request.c.id)
                .limit(500)
                .with_for_update()
            )
            if cursor is not None:
                query = query.where(tuple_(request.c.project_id, request.c.id) > cursor)
            rows = conn.execute(query).all()
            if not rows:
                break
            cursor = (rows[-1].project_id, rows[-1].id)
            keys = [(row.project_id, row.id) for row in rows]
            keep: set[tuple[str, str]] = set()
            for row in conn.execute(
                select(design_revision.c.project_id, design_revision.c.artifact_ids).where(
                    tuple_(design_revision.c.project_id, design_revision.c.request_id).in_(keys)
                )
            ):
                keep.update((row.project_id, item) for item in row.artifact_ids)
            approvals = conn.execute(
                select(
                    approval.c.project_id,
                    approval.c.request_id,
                    approval.c.evidence_digest,
                    approval.c.head_sha,
                ).where(
                    tuple_(approval.c.project_id, approval.c.request_id).in_(keys), approval.c.gate == "pr"
                )
            )
            by_request: dict[tuple[str, str], list[tuple[str | None, str | None]]] = {}
            for row in approvals:
                by_request.setdefault((row.project_id, row.request_id), []).append(
                    (row.evidence_digest, row.head_sha)
                )
            artifacts = (
                conn.execute(
                    select(artifact).where(tuple_(artifact.c.project_id, artifact.c.request_id).in_(keys))
                )
                .mappings()
                .all()
            )
            ids = [(row["project_id"], row["id"]) for row in artifacts]
            # Plan của request khác cũng có thể trỏ tới artifact này (khóa ngoại).
            for start in range(0, len(ids), 500):
                used = tuple_(plan.c.project_id, plan.c.artifact_id).in_(ids[start : start + 500])
                keep.update(
                    (row.project_id, row.artifact_id)
                    for row in conn.execute(select(plan.c.project_id, plan.c.artifact_id).where(used))
                )
            for row in artifacts:
                if row["kind"] not in ("evidence", "pr"):
                    continue
                if any(
                    (digest is not None and row["sha256"] == digest)
                    or (head is not None and row["head_sha"] == head)
                    for digest, head in by_request.get((row["project_id"], row["request_id"]), [])
                ):
                    keep.add((row["project_id"], row["id"]))
                    keep.update((row["project_id"], item) for item in _references(row["content"]))
            candidates = [
                (row["project_id"], row["id"])
                for row in artifacts
                if (row["project_id"], row["id"]) not in keep
                and (row["retain_until"] is None or row["retain_until"] < now)
            ]
            for start in range(0, len(candidates), 500):
                result = conn.execute(
                    delete(artifact).where(
                        tuple_(artifact.c.project_id, artifact.c.id).in_(candidates[start : start + 500])
                    )
                )
                deleted += result.rowcount
    try:
        directory = os.open(settings.data_dir / "quarantine", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        pass
    else:
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    info = entry.stat(follow_symlinks=False)
                    if (
                        entry.name.startswith("suspected-")
                        and stat.S_ISREG(info.st_mode)
                        and info.st_mtime < (now - timedelta(days=30)).timestamp()
                    ):
                        os.unlink(entry.name, dir_fd=directory)
        finally:
            os.close(directory)
    # Đầu ra thô được giữ khi attempt còn tồn tại qua tham chiếu tool_output.
    with engine.begin() as conn:
        blobs = collect_orphans(conn, BlobStore(settings.data_dir))
    return {
        "events": events,
        "artifacts": deleted,
        "blobs": len(blobs) if blobs is not None else 0,
        "blobs_skipped": blobs is None,
    }
