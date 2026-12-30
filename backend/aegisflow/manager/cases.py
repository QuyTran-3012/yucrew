"""Hồ sơ lỗi trong giao dịch chốt; không đọc file hay gọi model."""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta
from typing import TYPE_CHECKING
from uuid import uuid4

from sqlalchemy import Connection, Row, func, insert, select, true, update
from sqlalchemy.dialects.postgresql import distinct_on

from aegisflow.context.projection import mask_secrets
from aegisflow.contracts.base import canonical_json
from aegisflow.contracts.entities import ErrorKind
from aegisflow.db import tables as t
from aegisflow.execution.adapter import LastError
from aegisflow.manager.decide import accepted_cases
from aegisflow.manager.settings import read
from aegisflow.orchestration.quota_outcome import stored_error

if TYPE_CHECKING:
    from aegisflow.orchestration.claim import Lease
    from aegisflow.orchestration.registry import Registry

_ERRORS = frozenset(
    {
        ErrorKind.TIMEOUT,
        ErrorKind.CRASH,
        ErrorKind.TEST_FAIL,
        ErrorKind.NO_CHANGE,
        ErrorKind.ARTIFACT_INVALID,
        ErrorKind.SCOPE_VIOLATION,
        ErrorKind.REVIEW_CHANGES,
        ErrorKind.DESIGN_CHECK_FAIL,
        ErrorKind.QA_FAIL,
        ErrorKind.DESIGN_DRIFT,
        ErrorKind.PREVIEW_UNAVAILABLE,
        ErrorKind.ENVIRONMENT_MISSING,
        ErrorKind.STALE_REVISION,
        ErrorKind.SANDBOX_VIOLATION,
        ErrorKind.SECURITY_BLOCKED,
    }
)


def _normalise(value: str) -> str:
    value = mask_secrets(value.encode()).decode("utf-8", "replace")
    value = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", value)
    value = re.sub(r"\b\d{4}-\d{2}-\d{2}[T ][\d:.]+(?:Z|[+-]\d{2}:?\d{2})?", " ", value)
    value = re.sub(r"\b\d{1,2}:\d{2}:\d{2}(?:\.\d+)?\b", " ", value)
    value = re.sub(r"(?:/private)?/(?:tmp|var/tmp)/[^\s\"']+", " ", value)
    value = re.sub(r":\d+(?::\d+)?\b|\bline \d+\b|\b\d+(?:\.\d+)?\s*(?:ms|seconds?|s)\b", "", value)
    return " ".join(value.split())


def signature(stage: str, task: str | None, kind: str, command: str | None, error: str | None) -> str:
    lines = (error or "").splitlines()
    first = next(
        (line for line in lines if re.search(r"\b(?:\w*Error|\w*Exception|error|fatal|FAIL)\b", line)), None
    )
    first = first or next((line for line in lines if line.strip()), "")
    return hashlib.sha256(
        canonical_json(
            {
                "stage": stage,
                "task": task,
                "kind": kind,
                "command": _normalise(command) if command is not None else None,
                "error": _normalise(first) if first else None,
            }
        )
    ).hexdigest()


def _fingerprints(
    conn: Connection, request: Row, run: Row, lease: Lease, kind: ErrorKind, cause: LastError | None
):
    reports = conn.execute(
        select(t.artifact.c.kind, t.artifact.c.content)
        .where(
            t.artifact.c.project_id == request.project_id,
            t.artifact.c.attempt_id == lease.attempt_id,
            t.artifact.c.stage_run_id == run.id,
        )
        .order_by(t.artifact.c.id)
    ).all()
    command, error = None, None
    for report in reports:
        if report.kind == "verify" and isinstance(report.content, dict):
            failed = next((c for c in report.content.get("commands", ()) if c.get("exit_code") != 0), None)
            if failed is not None:
                command, error = failed.get("cmd"), failed.get("output_tail")
                break
    if error is None and cause is not None:
        error = "\n".join((cause.code, *cause.items))
    if error is None:
        error = str([row.content for row in reports if row.content is not None]) if reports else None
    code = (
        conn.scalar(
            select(t.artifact.c.sha256)
            .where(
                t.artifact.c.project_id == request.project_id,
                t.artifact.c.request_id == request.id,
                t.artifact.c.task_id.is_not_distinct_from(run.task_id),
                t.artifact.c.kind.in_(("diff", "unfinished_diff")),
                t.artifact.c.created_at
                <= conn.scalar(
                    select(t.attempt.c.ended_at).where(
                        t.attempt.c.project_id == request.project_id, t.attempt.c.id == lease.attempt_id
                    )
                ),
            )
            .order_by(t.artifact.c.created_at.desc(), t.artifact.c.id.desc())
            .limit(1)
        )
        if run.task_id
        else None
    )
    return signature(run.stage_id, run.task_id, kind.value, command, error), code


def open_case(
    conn: Connection,
    lease: Lease,
    request: Row,
    run: Row,
    kind: ErrorKind,
    reason: str,
    original_status: str,
    at: datetime,
    *,
    registry: Registry,
    cause: LastError | None = None,
) -> bool:
    """Bên gọi giữ khóa request → task → run → attempt; luật cố định đã từ chối."""
    conn.execute(
        update(t.manager_case)
        .where(
            t.manager_case.c.project_id == request.project_id,
            t.manager_case.c.request_id == request.id,
            t.manager_case.c.outcome == "pending",
        )
        .values(outcome="failed_again")
    )
    settings = read(conn)
    if not settings.enabled or registry.workflows[request.workflow].generated:
        return False
    if (
        kind not in _ERRORS
        or request.status not in ("running", "planning", "paused", "pr_open")
        or reason not in {kind.value, "retry_limit", "no_test_suite"}
        or stored_error(conn, lease) is not None
    ):
        return False
    security = conn.scalars(
        select(t.artifact.c.content)
        .where(
            t.artifact.c.project_id == request.project_id,
            t.artifact.c.request_id == request.id,
            t.artifact.c.kind == "security",
        )
        .ext(distinct_on(t.artifact.c.task_id))
        .order_by(t.artifact.c.task_id, t.artifact.c.created_at.desc(), t.artifact.c.id.desc())
    ).all()
    security_stop = any(
        f.get("status") == "open" and f.get("severity") in ("high", "critical")
        for report in security
        if report is not None
        for f in report.get("findings", ())
    )
    case = t.manager_case
    if (
        conn.scalar(
            select(case.c.id).where(
                case.c.project_id == request.project_id, case.c.attempt_id == lease.attempt_id
            )
        )
        is not None
    ):
        return True
    from aegisflow.manager.question import task_window

    window = task_window(conn, request.project_id, request.id, run.task_id)
    if window is not None:
        at = max(at, window + timedelta(microseconds=1))
    total, task_total = conn.execute(
        select(
            func.count(),
            func.count().filter(
                case.c.task_id.is_not_distinct_from(run.task_id),
                case.c.created_at > window if window else true(),
            ),
        ).where(
            case.c.project_id == request.project_id,
            case.c.request_id == request.id,
            accepted_cases(),
        )
    ).one()
    stop = (
        "security_high"
        if security_stop or kind is ErrorKind.SECURITY_BLOCKED
        else "sandbox_violation"
        if kind is ErrorKind.SANDBOX_VIOLATION
        else "per_request"
        if total >= settings.perRequest
        else "per_task"
        if run.task_id is not None and task_total >= settings.perTask
        else None
    )
    fingerprint, code = _fingerprints(conn, request, run, lease, kind, cause)
    if stop is not None:
        conn.execute(
            insert(t.manager_decision).values(
                project_id=request.project_id,
                request_id=request.id,
                id=uuid4().hex,
                code="manager_case_stopped",
                stage_run_id=run.id,
                attempt_id=lease.attempt_id,
                cause=stop,
                action="stopped",
                remaining_retries=0,
                at=at,
                event_key=f"manager_case_stopped:{lease.attempt_id}",
                before={"task_cases": task_total, "request_cases": total, "signature": fingerprint},
                after={"reason": stop, "allowed": False},
            )
        )
    conn.execute(
        insert(case).values(
            project_id=request.project_id,
            id=uuid4().hex,
            request_id=request.id,
            stage_run_id=run.id,
            attempt_id=lease.attempt_id,
            task_id=run.task_id,
            stage_id=run.stage_id,
            error_kind=kind.value,
            blocked_reason=reason,
            original_status=original_status,
            signature=fingerprint,
            code_digest=code,
            state="stopped" if stop else "queued",
            stop_reason=stop,
            ended_at=at if stop else None,
            created_at=at,
        )
    )
    return True


def close_open(conn: Connection, project_id: str, request_id: str, reason: str, at: datetime) -> None:
    """Lệnh của chủ dự án đã giữ khóa request và công việc trước khi đóng hồ sơ."""
    from aegisflow.manager.question import close_questions

    close_questions(conn, project_id, request_id, reason, at)
    case = t.manager_case
    closed = conn.execute(
        update(case)
        .where(
            case.c.project_id == project_id,
            case.c.request_id == request_id,
            case.c.state.in_(("queued", "asking")),
        )
        .values(
            state="stopped",
            stop_reason=reason,
            ended_at=at,
            claim_owner=None,
            claim_expires_at=None,
            revision=case.c.revision + 1,
        )
        .returning(case.c.blocked_reason)
    ).first()
    if closed is not None:
        conn.execute(
            update(t.request)
            .where(
                t.request.c.project_id == project_id,
                t.request.c.id == request_id,
                t.request.c.blocked_reason == "manager_fixing",
            )
            .values(blocked_reason=closed.blocked_reason)
        )
