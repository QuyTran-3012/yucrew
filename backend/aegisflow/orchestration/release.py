"""Tiếp tục request sau khi đối soát đã hoàn tất."""

from datetime import datetime
from uuid import uuid4

from sqlalchemy import Connection, Row, exists, insert, or_, select

from aegisflow.api.artifacts import ArtifactRef, PreparedArtifact
from aegisflow.api.decisions import change
from aegisflow.contracts.artifacts import BrowserQa, Review, Verify
from aegisflow.contracts.entities import ErrorKind, RequestStatus
from aegisflow.db import tables as t
from aegisflow.events import append_event
from aegisflow.orchestration.claim import Lease
from aegisflow.orchestration.commit import finish_failure
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.orchestration.quota_outcome import stored_error
from aegisflow.orchestration.registry import Registry
from aegisflow.orchestration.schedule import block_request
from aegisflow.orchestration.transitions import next_request_status


def unresolved(project_id, request_id):
    pending = exists().where(
        t.external_operation.c.project_id == project_id,
        t.external_operation.c.request_id == request_id,
        t.external_operation.c.status.in_(("intended", "unknown")),
    )
    # Hộp mở được xét riêng; DB bảo đảm hộp đóng đã xác nhận.
    observed_runtime = exists().where(
        t.runtime_attempt.c.project_id == t.attempt.c.project_id,
        t.runtime_attempt.c.attempt_id == t.attempt.c.id,
    )
    alive = exists().where(
        t.recovery_step.c.project_id == project_id,
        t.recovery_step.c.attempt_id == t.attempt.c.id,
        t.attempt.c.project_id == project_id,
        t.attempt.c.request_id == request_id,
        t.recovery_step.c.step == "process",
        t.recovery_step.c.result["status"].astext != "stopped",
        ~observed_runtime,
    )
    runtime_open = exists().where(
        t.attempt.c.project_id == project_id,
        t.attempt.c.request_id == request_id,
        t.runtime_attempt.c.project_id == t.attempt.c.project_id,
        t.runtime_attempt.c.attempt_id == t.attempt.c.id,
        t.runtime_attempt.c.closed_at.is_(None),
    )
    return or_(pending, alive, runtime_open)


def release(
    conn: Connection, request_row: Row, *, registry: Registry | None, policy: EnginePolicy, now: datetime
) -> bool:
    if request_row.status != "blocked" or request_row.blocked_reason != "reconciliation_required":
        return False
    project_id, request_id = request_row.project_id, request_row.id
    for table in (t.task, t.stage_run, t.attempt):
        conn.execute(
            select(table.c.id)
            .where(table.c.project_id == project_id, table.c.request_id == request_id)
            .order_by(table.c.id)
            .with_for_update()
        ).all()
    if conn.scalar(select(unresolved(project_id, request_id))):
        return False
    if registry is None:
        change(conn, t.request, request_row, blocked_reason="crash", updated_at=now)
        return True
    run = conn.execute(
        select(t.stage_run)
        .where(
            t.stage_run.c.project_id == project_id,
            t.stage_run.c.request_id == request_id,
            t.stage_run.c.step_index == request_row.cursor,
            t.stage_run.c.status.in_(("running", "queued", "cancelled")),
        )
        .order_by(t.stage_run.c.run_no.desc(), t.stage_run.c.revision.desc())
        .limit(1)
    ).first()
    if run is None or request_row.previous_status is None:
        change(conn, t.request, request_row, blocked_reason="crash", updated_at=now)
        return True
    attempt = conn.execute(
        select(t.attempt)
        .where(t.attempt.c.project_id == project_id, t.attempt.c.stage_run_id == run.id)
        .order_by(t.attempt.c.generation.desc())
        .limit(1)
    ).first()
    status = next_request_status(RequestStatus(request_row.status), f"resume_{request_row.previous_status}")
    change(
        conn, t.request, request_row, status=status, blocked_reason=None, previous_status=None, updated_at=now
    )
    request = conn.execute(
        select(t.request).where(t.request.c.project_id == project_id, t.request.c.id == request_id)
    ).one()
    reason = "claim"
    allowed = True
    if (
        run.status != "queued"
        and attempt is not None
        and attempt.ended_at is not None
        and attempt.error_kind is not None
    ):
        if run.status == "cancelled":
            change(conn, t.stage_run, run, status="running")
            run = conn.execute(
                select(t.stage_run).where(t.stage_run.c.project_id == project_id, t.stage_run.c.id == run.id)
            ).one()
        if attempt.lease_expires_at is None:
            raise ValueError("reconciliation_run_invalid")
        lease = Lease(
            project_id=project_id,
            request_id=request_id,
            run_id=run.id,
            attempt_id=attempt.id,
            generation=attempt.generation,
            policy_epoch=attempt.policy_epoch,
            expires_at=attempt.lease_expires_at,
        )
        error = stored_error(conn, lease) or ErrorKind(attempt.error_kind)
        reports = []
        unreadable = False
        models = {"verify": Verify, "review": Review, "browser_qa": BrowserQa}
        for artifact in conn.execute(
            select(t.artifact).where(
                t.artifact.c.project_id == project_id,
                t.artifact.c.attempt_id == attempt.id,
                t.artifact.c.kind.in_(tuple(models)),
            )
        ):
            try:
                content = models[artifact.kind].model_validate(artifact.content).model_dump(mode="json")
                ref = ArtifactRef.model_validate(
                    {key: artifact._mapping[key] for key in ArtifactRef.model_fields}
                )
                reports.append(
                    PreparedArtifact(
                        ref=ref,
                        data=b"",
                        content=content,
                        size_bytes=artifact.size_bytes,
                        producer=artifact.producer,
                    )
                )
            except ValueError:
                unreadable = True
                break
        if unreadable:
            block_request(conn, request, error.value, now)
            reason = error.value
            allowed = False
        else:
            result = finish_failure(
                conn,
                lease,
                request,
                run,
                error,
                registry=registry,
                policy=policy,
                at=now,
                reports=tuple(reports),
            )
            reason = result.reason or result.action
            allowed = result.action in ("retry", "route")
    elif run.status == "cancelled":
        change(conn, t.stage_run, run, status="queued")
    extra_attempts = conn.scalar(
        select(t.request.c.extra_attempts).where(
            t.request.c.project_id == project_id, t.request.c.id == request_id
        )
    )
    if extra_attempts is None:
        raise ValueError("reconciliation_run_invalid")
    conn.execute(
        insert(t.manager_decision).values(
            project_id=project_id,
            request_id=request_id,
            id=uuid4().hex,
            stage_run_id=run.id,
            code="reconciled",
            cause="reconciliation",
            action=reason,
            before={"stage": run.stage_id},
            after={"allowed": allowed},
            remaining_retries=max(
                0,
                registry.workflows[request.workflow].max_extra_attempts_per_request - extra_attempts,
            ),
            rule="reconciled",
            at=now,
        )
    )
    append_event(
        conn,
        project_id,
        "request.reconciled",
        {"requestId": request_id, "actor": "worker", "at": now.isoformat(), "reason": reason},
        actor_id=None,
    )
    return True
