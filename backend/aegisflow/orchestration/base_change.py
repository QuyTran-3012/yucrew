"""Áp dụng quyết định khi nhánh đích đã đổi."""

from datetime import datetime
from pathlib import Path
from uuid import uuid4

from sqlalchemy import Connection, or_, select

from aegisflow.api.blobs import BlobStore
from aegisflow.api.decisions import change, request_steps, step_values, supersede_gates
from aegisflow.context.manifests import ManifestMetadata
from aegisflow.context.pack import build_pack
from aegisflow.context.slicing import slice_pack
from aegisflow.context.source_tree import SourceRejected, SourceTree
from aegisflow.contracts.artifacts import ArtifactError, ContextPack, Plan, parse_artifact
from aegisflow.contracts.entities import GateKind
from aegisflow.db import tables as t
from aegisflow.delivery.carried_base import carried_bases
from aegisflow.delivery.carryover import BaseDecision, Impact, carryover_of
from aegisflow.events import append_event
from aegisflow.manager.plan_approval import approved_plan
from aegisflow.orchestration.registry import Registry
from aegisflow.orchestration.schedule import schedule_next


def _pack(conn: Connection, store: BlobStore, request) -> ContextPack | None:
    bases = (request.base_sha, *carried_bases(conn, request.project_id, request.id))
    rows = conn.execute(
        select(t.artifact.c.content, t.artifact.c.blob_sha256)
        .select_from(t.artifact.join(t.stage_run, t.artifact.c.stage_run_id == t.stage_run.c.id))
        .where(
            t.artifact.c.project_id == request.project_id,
            t.artifact.c.request_id == request.id,
            t.artifact.c.kind == "context_pack",
            t.artifact.c.base_sha.in_(bases),
            t.stage_run.c.status.notin_(("failed", "superseded")),
            t.stage_run.c.reason.is_distinct_from("superseded"),
        )
        .order_by(t.artifact.c.created_at.desc(), t.artifact.c.revision.desc(), t.artifact.c.id.desc())
    ).all()
    for row in rows:
        try:
            if row.content is not None:
                return ContextPack.model_validate(row.content)
            with store.open(row.blob_sha256) as handle:
                parsed = parse_artifact("context_pack", handle.read())
            if isinstance(parsed, ContextPack):
                return parsed
        except (ArtifactError, OSError, ValueError, RecursionError):
            continue
    return None


def impact_for(conn: Connection, store: BlobStore, clone: Path, request) -> Impact | None:
    """Lập phạm vi đã được duyệt, không giữ khóa khi đọc Git hay blob."""
    if request.base_sha is None:
        return None
    plan_row = conn.execute(
        select(t.plan.c.version, t.plan.c.payload)
        .where(t.plan.c.project_id == request.project_id, t.plan.c.request_id == request.id)
        .order_by(t.plan.c.version.desc())
        .limit(1)
    ).first()
    if plan_row is None:
        return None
    if approved_plan(conn, request.project_id, request.id, version=plan_row.version) is None:
        return None
    try:
        plan = Plan.model_validate(plan_row.payload)
        pack = _pack(conn, store, request)
        if pack is None or (
            plan.base_sha != request.base_sha
            and plan.base_sha not in carried_bases(conn, request.project_id, request.id)
        ):
            return None
        tree = SourceTree(clone, request.base_sha)
        current_pack = build_pack(tree, pack.config_digest)
        reads = {
            path for task in plan.tasks for path in slice_pack(current_pack, tree, task.allowed_files).paths
        }
    except (SourceRejected, ValueError, RecursionError):
        return None

    rows = conn.execute(
        select(t.context_manifest.c.stage_id, t.context_manifest.c.manifest).where(
            t.context_manifest.c.project_id == request.project_id,
            t.context_manifest.c.request_id == request.id,
            t.context_manifest.c.status == "compiled",
        )
    ).all()
    if not rows:
        return None
    try:
        rules = {
            rule.path
            for row in rows
            for rule in ManifestMetadata.model_validate(
                {**dict(row.manifest), "stage_id": row.stage_id}
            ).rules
        }
    except (TypeError, ValueError, RecursionError):
        return None
    return Impact(
        allowed=tuple(sorted({path for task in plan.tasks for path in task.allowed_files})),
        read=tuple(sorted(reads)),
        rules=tuple(sorted(rules)),
    )


def _active_approval(conn: Connection, request, gate: str):
    return conn.execute(
        select(t.approval)
        .where(
            t.approval.c.project_id == request.project_id,
            t.approval.c.request_id == request.id,
            t.approval.c.gate == gate,
            t.approval.c.decision == "approved",
            t.approval.c.active,
        )
        .order_by(t.approval.c.decided_at.desc(), t.approval.c.id.desc())
        .limit(1)
    ).first()


def _supersede_runs(conn: Connection, request, start: int) -> None:
    rows = conn.execute(
        select(t.stage_run)
        .where(
            t.stage_run.c.project_id == request.project_id,
            t.stage_run.c.request_id == request.id,
            t.stage_run.c.step_index >= start,
        )
        .order_by(t.stage_run.c.id)
        .with_for_update()
    ).all()
    for row in rows:
        if row.status == "skipped":
            continue
        change(
            conn,
            t.stage_run,
            row,
            reason="superseded",
            status="cancelled" if row.status == "queued" else row.status,
        )


def _current_plan(conn: Connection, request):
    return conn.execute(
        select(t.plan)
        .where(t.plan.c.project_id == request.project_id, t.plan.c.request_id == request.id)
        .order_by(t.plan.c.version.desc())
        .limit(1)
        .with_for_update()
    ).first()


def apply_base_change(
    conn: Connection,
    registry: Registry,
    request_id: str,
    *,
    from_base: str,
    to_base: str,
    assessed,
    plan_version: int,
    decision: BaseDecision,
    now: datetime,
) -> bool:
    """Đổi base và vô hiệu hóa bằng chứng cũ trong một giao dịch của bên gọi."""
    request = conn.execute(
        select(t.request).where(t.request.c.id == request_id).with_for_update()
    ).one_or_none()
    if request is None or request.base_sha != from_base:
        return False
    if (
        request.agent_version != assessed.agent_version
        or assessed.base_sha != from_base
        or request.head_sha != assessed.head_sha
        or request.cursor != assessed.cursor
        or request.status != assessed.status
        or request.policy_epoch != assessed.policy_epoch
        or request.status not in ("pr_open", "running")
    ):
        return False
    plan = _current_plan(conn, request)
    if plan is None or plan.version != plan_version:
        return False
    accepted = approved_plan(conn, request.project_id, request.id, version=plan.version)
    if accepted is None:
        return False
    steps = request_steps(conn, registry, request)
    workflow = registry.workflows[request.workflow]
    final_start = len(steps) - len(workflow.final.stages)
    if not workflow.final.stages or request.cursor < final_start:
        return False
    pr = _active_approval(conn, request, "pr")
    if pr is not None and (pr.head_sha != request.head_sha or pr.base_sha != from_base):
        return False
    # Khóa đúng thứ tự để kiểm lần cuối trước khi đổi trạng thái.
    conn.execute(
        select(t.task)
        .where(t.task.c.project_id == request.project_id, t.task.c.request_id == request.id)
        .order_by(t.task.c.id)
        .with_for_update()
    ).all()
    runs = conn.execute(
        select(t.stage_run)
        .where(t.stage_run.c.project_id == request.project_id, t.stage_run.c.request_id == request.id)
        .order_by(t.stage_run.c.id)
        .with_for_update()
    ).all()
    if any(row.status == "running" for row in runs):
        return False
    if (
        conn.scalar(
            select(t.external_operation.c.id)
            .where(
                t.external_operation.c.project_id == request.project_id,
                or_(
                    t.external_operation.c.kind == "merge",
                    (t.external_operation.c.kind == "close_pr")
                    & (t.external_operation.c.request_id == request.id),
                ),
                t.external_operation.c.status.in_(("intended", "unknown")),
            )
            .limit(1)
        )
        is not None
    ):
        return False

    supersede_gates(conn, request, (GateKind.PR,), "", now)
    changed = len(decision.changed_paths)
    fetched_at = conn.scalar(
        select(t.repository_binding.c.remote_fetched_at).where(
            t.repository_binding.c.project_id == request.project_id,
            t.repository_binding.c.archived_at.is_(None),
            t.repository_binding.c.remote_sha == to_base,
        )
    )
    if decision.outcome == "stale":
        change(
            conn,
            t.request,
            request,
            status="blocked",
            blocked_reason="stale_revision",
            merge=None,
            updated_at=now,
        )
    elif decision.outcome == "replan":
        supersede_gates(conn, request, (GateKind.PLAN, GateKind.DESIGN), "", now)
        _supersede_runs(conn, request, 0)
        start = step_values(steps, 0)
        change(
            conn,
            t.request,
            request,
            base_sha=to_base,
            base_fetched_at=fetched_at,
            base_refresh_error=None,
            merge=None,
            status="planning",
            blocked_reason=None,
            updated_at=now,
            **start,
        )
        current = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
        schedule_next(conn, current, registry=registry, now=now)
    else:
        for gate_name in ("plan", "design"):
            approval = (
                accepted.approval if gate_name == "plan" else _active_approval(conn, request, gate_name)
            )
            if approval is not None:
                payload = carryover_of(
                    decision,
                    approval_id=approval.id,
                    gate=gate_name,
                    from_base=from_base,
                    to_base=to_base,
                )
                conn.execute(
                    t.approval_carryover.insert().values(
                        project_id=request.project_id,
                        id=uuid4().hex,
                        approval_id=approval.id,
                        payload=payload.model_dump(mode="json"),
                    )
                )
        start = final_start
        if request.workflow == "bugfix":
            reproduce = workflow.after_plan[0]
            start = next(i for i, step in enumerate(steps) if step.stage_id == reproduce)
            tasks = conn.execute(
                select(t.task)
                .where(t.task.c.project_id == request.project_id, t.task.c.request_id == request.id)
                .order_by(t.task.c.id)
                .with_for_update()
            ).all()
            for task in tasks:
                if task.status != "cancelled":
                    change(conn, t.task, task, status="queued")
        _supersede_runs(conn, request, start)
        values = step_values(steps, start)
        change(
            conn,
            t.request,
            request,
            base_sha=to_base,
            base_fetched_at=fetched_at,
            base_refresh_error=None,
            merge=None,
            status="running",
            blocked_reason=None,
            updated_at=now,
            **values,
        )
        current = conn.execute(select(t.request).where(t.request.c.id == request.id)).one()
        schedule_next(conn, current, registry=registry, now=now)
    append_event(
        conn,
        request.project_id,
        "request.base_changed",
        {
            "actor": "worker",
            "at": now.isoformat(),
            "requestId": request.id,
            "fromBase": from_base,
            "toBase": to_base,
            "outcome": decision.outcome,
            "reason": decision.reason,
            "changedFiles": changed,
        },
        actor_id=None,
    )
    return True
