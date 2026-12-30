"""Bằng chứng phạm vi CLI và skill được duyệt ở cổng Plan."""

import hashlib
import json
from typing import Any

from sqlalchemy import Connection, Row, select

from aegisflow.db.tables import runtime_profile
from aegisflow.orchestration.registry import Registry


def enabled_clis(conn: Connection, lock: bool = False) -> tuple[str, ...]:
    """Khóa cả profile đang tắt để việc bật CLI không vượt qua lần duyệt."""
    query = (
        select(runtime_profile)
        .where(runtime_profile.c.id.in_(("claude-linux", "codex-linux")))
        .order_by(runtime_profile.c.id)
    )
    if lock:
        query = query.with_for_update(read=True)
    return tuple(
        sorted(
            row.cli
            for row in conn.execute(query)
            if row.id == f"{row.cli}-linux"
            and row.cli in ("claude", "codex")
            and row.status == "enabled"
            and row.enabled_at is not None
        )
    )


def gate_scope(
    conn: Connection,
    registry: Registry,
    plan_row: Row[Any],
    clis: tuple[str, ...],
    *,
    config_version: str | None = None,
) -> dict[str, Any]:
    """Băm tổ hợp cho mọi CLI, không dùng CLI của lượt tạo plan làm giới hạn."""
    config_version = config_version if config_version is not None else registry.digest
    clis = tuple(sorted(set(clis)))
    tasks = plan_row.payload.get("tasks", ())
    combinations = sorted(
        (task["key"], skill["stage"], skill["id"], skill["sha256"], cli)
        for task in tasks
        for skill in task.get("skills", ())
        for cli in clis
    )
    evidence = {
        "plan_digest": plan_row.digest,
        "plan_version": plan_row.version,
        "clis": clis,
        "config_version": config_version,
        "tasks": sorted(task["key"] for task in tasks),
        "combinations": combinations,
    }
    digest = hashlib.sha256(json.dumps(evidence, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {
        "enabled_clis": list(clis),
        "scope_digest": digest,
        "config_version": config_version,
        "scope_plan_version": plan_row.version,
    }
