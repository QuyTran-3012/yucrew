"""Tải snapshot bất biến của console và danh sách project."""

from collections import defaultdict
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import Connection, func, or_, select

from aegisflow.api.blobs import BlobStore
from aegisflow.api.console_rows import load_request_views
from aegisflow.api.decisions import missing
from aegisflow.api.request_views import rows_of
from aegisflow.api.security import require_actor, require_project
from aegisflow.api.sessions import Actor
from aegisflow.api.views import (
    ConsoleSnapshot,
    KnowledgeWaiting,
    ServiceHealthView,
)
from aegisflow.contracts.entities import (
    RequestStatus,
)
from aegisflow.db import tables
from aegisflow.db.engine import etag_of
from aegisflow.effective_settings import effective
from aegisflow.orchestration.design_scope import known_has_code
from aegisflow.orchestration.health import readiness
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.orchestration.registry import Registry
from aegisflow.settings import Settings

router = APIRouter()
_PREFIX = "/api/v1/projects/{project_id}"
_FINISHED = {RequestStatus.MERGED, RequestStatus.CANCELLED}


def _tokens(attempts: list[Any], usage_by: dict[str, list[Any]]) -> int | None:
    """None khi một lượt chạy model chưa có đủ số liệu."""
    total = 0
    for item in attempts:
        records = usage_by.get(item.id, [])
        counts = [(u.payload.get("input_total"), u.payload.get("output_total")) for u in records]
        if item.model and (not counts or any(None in pair for pair in counts)):
            return None
        total += sum((left or 0) + (right or 0) for left, right in counts)
    return total


def repository_has_code(conn: Connection, project_id: str, data_dir: Path) -> bool | None:
    binding = conn.execute(
        select(tables.repository_binding).where(
            tables.repository_binding.c.project_id == project_id,
            tables.repository_binding.c.archived_at.is_(None),
        )
    ).first()
    if not binding or binding.status != "ready" or binding.permissions.get("can_read") is not True:
        return None
    return known_has_code(binding.clone_path, binding.remote_sha, data_dir)


def load_console(
    conn: Connection, registry: Registry, store: BlobStore, project_id: str, settings: Settings
) -> ConsoleSnapshot:
    """Đọc mọi bảng một lần trong cùng snapshot MVCC rồi ghép ở Python."""
    project = conn.execute(select(tables.project).where(tables.project.c.id == project_id)).first()
    counter = conn.execute(
        select(tables.stream_counter).where(tables.stream_counter.c.project_id == project_id)
    ).first()
    if project is None or counter is None:
        raise missing()
    finished = (
        select(tables.request.c.id)
        .where(
            tables.request.c.project_id == project_id,
            tables.request.c.status.in_(tuple(status.value for status in _FINISHED)),
        )
        .order_by(tables.request.c.updated_at.desc(), tables.request.c.id.desc())
        .limit(100)
    )
    chosen = list(
        conn.execute(
            select(tables.request)
            .where(
                tables.request.c.project_id == project_id,
                or_(
                    tables.request.c.status.not_in(tuple(status.value for status in _FINISHED)),
                    tables.request.c.id.in_(finished),
                ),
            )
            .order_by(tables.request.c.created_at, tables.request.c.id)
        )
    )
    loaded = load_request_views(conn, registry, store, project_id, chosen, settings)
    ids = {row.id for row in chosen}
    version, source = tables.knowledge_version, tables.knowledge_source
    waiting = dict(
        conn.execute(
            select(version.c.status, func.count())
            .join(source, source.c.id == version.c.source_id)
            .where(source.c.project_id == project_id, version.c.status.in_(("pending", "approved")))
            .group_by(version.c.status)
        ).all()
    )
    event_rows = conn.execute(
        select(tables.event)
        .where(tables.event.c.project_id == project_id)
        .order_by(tables.event.c.stream_seq.desc())
        .limit(200)
    ).all()[::-1]
    diff_rows = rows_of(conn, tables.request_diff, project_id, ids)
    check_rows = loaded["check_rows"]
    manager_rows = rows_of(conn, tables.manager_decision, project_id, ids)
    run_rows = loaded["run_rows"]
    attempt_rows = loaded["attempt_rows"]
    usage_by = loaded["usage_by"]
    events = tuple(
        {
            "project_id": e.project_id,
            "stream_seq": e.stream_seq,
            "schema_version": e.schema_version,
            "type": e.type,
            "payload": e.payload,
            "attempt_id": e.attempt_id,
            "generation": e.generation,
            "policy_epoch": e.policy_epoch,
        }
        for e in event_rows
    )
    command_log = tuple(
        {
            "revision": 1,
            "etag": etag_of(e.actor_id, 1),
            "operation": e.type,
            "at": e.payload["at"],
            "actor": e.payload["actor"],
        }
        for e in event_rows
        if e.actor_id and e.payload.get("at") is not None and e.payload.get("actor") is not None
    )
    diffs = tuple(
        {
            "revision": r.revision,
            "etag": etag_of(r.id, r.revision),
            "requestId": r.request_id,
            "headSha": r.head_sha,
            "text": r.text,
            "files": tuple(r.files),
        }
        for r in sorted(diff_rows, key=lambda x: (x.created_at, x.id))
    )
    # Trang đọc mọi dòng của một head: chỉ gửi kết quả mới nhất của từng mục kiểm.
    newest_checks = {
        (r.request_id, r.head_sha, r.code): r for r in sorted(check_rows, key=lambda x: (x.created_at, x.id))
    }
    checks = tuple(
        {
            "revision": r.revision,
            "etag": etag_of(r.id, r.revision),
            "requestId": r.request_id,
            "headSha": r.head_sha,
            "code": r.code,
            "passed": r.passed,
        }
        for r in newest_checks.values()
    )
    managers = tuple(
        {
            "revision": r.revision,
            "etag": etag_of(r.id, r.revision),
            "code": r.code,
            "at": r.at,
            "requestId": r.request_id,
            "source": r.source,
            "cause": r.cause,
            "action": r.action,
            "remainingRetries": r.remaining_retries,
        }
        for r in sorted(manager_rows, key=lambda x: (x.at, x.id))
    )
    stage_by_id = {s.id: s for s in run_rows}
    simulated = settings.execution == "simulated"
    fleet: list[dict[str, Any]] = []
    by_role: dict[str, list[Any]] = defaultdict(list)
    for attempt in sorted(attempt_rows, key=lambda item: (item.started_at, item.id)):
        run = stage_by_id.get(attempt.stage_run_id)
        if run is not None and run.stage_id in registry.stages:
            by_role[registry.stages[run.stage_id].role].append(attempt)
    for role in by_role:
        role_attempts = by_role[role]
        fleet.append(
            {
                "revision": 1,
                "etag": etag_of(role, 1),
                "role": role,
                "executor": (
                    "Model adapter" if any(a.model for a in role_attempts) else "Deterministic worker"
                )
                + (" (simulated)" if simulated else ""),
                "status": "running" if any(a.ended_at is None for a in role_attempts) else "idle",
                "runs": len(role_attempts),
                "passed": sum(
                    1
                    for a in role_attempts
                    if a.ended_at is not None
                    and not a.error_kind
                    and stage_by_id[a.stage_run_id].status == "succeeded"
                ),
                "tokens": _tokens(role_attempts, usage_by),
            }
        )
    return ConsoleSnapshot(
        projectId=project_id,
        projectName=project.name,
        repositoryHasCode=repository_has_code(conn, project_id, settings.data_dir),
        streamSeq=counter.last_seq,
        simulated=simulated,
        requests=loaded["requests"],
        tasks=loaded["tasks"],
        gates=loaded["gates"],
        stageRuns=loaded["stageRuns"],
        attempts=loaded["attempts"],
        artifacts=loaded["artifacts"],
        events=events,
        managerDecisions=managers,
        fleet=tuple(fleet),
        commandLog=command_log,
        diffs=diffs,
        prChecks=checks,
        knowledgeWaiting=KnowledgeWaiting(
            pending=waiting.get("pending", 0), approved=waiting.get("approved", 0)
        ),
    )


@router.get("/api/v1/projects")
def list_projects(
    http: Request, actor: Annotated[Actor, Depends(require_actor)]
) -> tuple[dict[str, str], ...]:
    with http.app.state.engine.connect() as conn:
        rows = conn.execute(
            select(tables.project.c.id, tables.project.c.name)
            .join(tables.project_member, tables.project_member.c.project_id == tables.project.c.id)
            .where(tables.project_member.c.actor_id == actor.id)
            .order_by(tables.project.c.name, tables.project.c.id)
        )
        return tuple({"projectId": row.id, "name": row.name} for row in rows)


@router.get(_PREFIX + "/snapshot", response_model=ConsoleSnapshot)
def snapshot(
    project_id: str, http: Request, response: Response, actor: Annotated[Actor, Depends(require_actor)]
) -> ConsoleSnapshot:
    with http.app.state.engine.connect() as base:
        conn = base.execution_options(isolation_level="REPEATABLE READ")
        with conn.begin():
            conn.exec_driver_sql("SET TRANSACTION READ ONLY")
            require_project(actor, project_id, conn)
            settings = effective(conn, http.app.state.settings)
            result = load_console(
                conn,
                http.app.state.registry,
                BlobStore(settings.data_dir),
                project_id,
                settings,
            )
            response.headers["ETag"] = etag_of(project_id, result.stream_seq)
    return result


@router.get("/api/v1/service-health", response_model=ServiceHealthView)
def service_health(
    http: Request, response: Response, actor: Annotated[Actor, Depends(require_actor)]
) -> ServiceHealthView:
    with http.app.state.engine.connect() as conn:
        health = readiness(conn, policy=EnginePolicy())
    response.headers["Cache-Control"] = "no-store"
    return ServiceHealthView(
        worker=health.worker, servicePaused=health.service_paused, lastSeenAt=health.last_seen_at
    )
