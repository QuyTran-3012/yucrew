"""Trạng thái và ý định merge, không gọi dịch vụ ngoài."""

from datetime import datetime
from typing import Any, Literal, Self
from uuid import uuid4

from pydantic import model_validator
from sqlalchemy import and_, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Connection, Row
from sqlalchemy.exc import IntegrityError

from aegisflow.contracts.artifacts import SystemRecord
from aegisflow.contracts.base import Contract
from aegisflow.contracts.entities import RequestStatus
from aegisflow.db import tables as t
from aegisflow.delivery.transport import Remote
from aegisflow.events import append_event
from aegisflow.orchestration.dependencies import wake_dependents
from aegisflow.orchestration.transitions import next_request_status
from aegisflow.settings import Settings


class MergeState(Contract):
    state: Literal["waiting_github", "merged"]
    sha: str | None = None
    receipt: dict[str, Any] | None = None
    reasons: tuple[str, ...] = ()
    checked_at: str | None = None
    source: Literal["aegisflow", "external"] | None = None
    verification: Literal["verified", "external_unverified"] | None = None

    @model_validator(mode="after")
    def valid_state(self) -> Self:
        fields = (self.sha, self.source, self.verification)
        if (self.state == "merged" and any(v is None for v in fields)) or (
            self.state == "waiting_github" and any(v is not None for v in fields)
        ):
            raise ValueError("merge_state_invalid")
        return self

    def to_row(self) -> dict[str, Any]:
        row = self.model_dump(mode="json")
        row["checkedAt"] = row.pop("checked_at")
        return row


def merge_disabled_reasons(conn: Connection, settings: Settings) -> tuple[str, ...]:
    reasons = []
    if settings.merge == "off":
        reasons.append("merge_off")
    restored = conn.scalar(
        select(t.audit_log.c.id)
        .where(t.audit_log.c.action.in_(("backup.restore", "backup.rehearsed")))
        .limit(1)
    )
    if restored is None:
        reasons.append("restore_not_rehearsed")
    return tuple(reasons)


def open_merge(conn: Connection, project_id: str) -> Row[Any] | None:
    return conn.execute(
        select(t.external_operation).where(
            t.external_operation.c.project_id == project_id,
            t.external_operation.c.kind == "merge",
            t.external_operation.c.status.in_(("intended", "unknown")),
        )
    ).first()


def open_close(conn: Connection, project_id: str, request_id: str) -> Row[Any] | None:
    """Trả ý định đóng PR chưa được đối soát."""
    return conn.execute(
        select(t.external_operation).where(
            t.external_operation.c.project_id == project_id,
            t.external_operation.c.request_id == request_id,
            t.external_operation.c.kind == "close_pr",
            t.external_operation.c.status.in_(("intended", "unknown")),
        )
    ).first()


def intend_close(
    conn: Connection,
    *,
    project_id: str,
    request_id: str,
    base_sha: str,
    head_sha: str,
    receipt: dict[str, Any],
) -> Row[Any]:
    """Ghi ý định đóng; dùng lại hàng thất bại cùng tuple."""
    op = t.external_operation
    same = (
        (op.c.project_id == project_id)
        & (op.c.request_id == request_id)
        & (op.c.kind == "close_pr")
        & (op.c.base_sha == base_sha)
        & (op.c.head_sha == head_sha)
    )
    conn.execute(
        insert(op)
        .values(
            project_id=project_id,
            id=uuid4().hex,
            request_id=request_id,
            kind="close_pr",
            base_sha=base_sha,
            head_sha=head_sha,
            status="intended",
            receipt=receipt,
        )
        .on_conflict_do_nothing()
    )
    conn.execute(
        update(op)
        .where(same, op.c.status == "failed")
        .values(status="intended", receipt=receipt, settled_at=None, created_at=func.now())
    )
    return conn.execute(select(op).where(same)).one()


def intend_merge(
    conn: Connection,
    *,
    project_id: str,
    request_id: str,
    base_sha: str,
    head_sha: str,
    receipt: dict[str, Any] | None,
) -> Row[Any] | None:
    """Giữ chỗ merge của project. None khi yêu cầu khác đang giữ; ý định đã hỏng được dùng lại."""
    op = t.external_operation
    conn.execute(
        insert(op)
        .values(
            project_id=project_id,
            id=uuid4().hex,
            request_id=request_id,
            kind="merge",
            base_sha=base_sha,
            head_sha=head_sha,
            status="intended",
            receipt=receipt,
        )
        .on_conflict_do_nothing()
    )
    same = (
        (op.c.project_id == project_id)
        & (op.c.request_id == request_id)
        & (op.c.kind == "merge")
        & (op.c.base_sha == base_sha)
        & (op.c.head_sha == head_sha)
    )
    try:
        with conn.begin_nested():
            conn.execute(
                update(op)
                .where(same, op.c.status == "failed")
                .values(status="intended", receipt=receipt, settled_at=None, created_at=func.now())
            )
    except IntegrityError:
        return None
    return conn.execute(select(op).where(same)).first()


def lock_scaffold_repository(conn: Connection, project_id: str, request_id: str) -> None:
    conn.execute(
        select(t.repository_binding.c.id)
        .join(t.bootstrap_link, t.bootstrap_link.c.project_id == t.repository_binding.c.project_id)
        .where(
            t.bootstrap_link.c.project_id == project_id,
            t.bootstrap_link.c.request_id == request_id,
            t.repository_binding.c.archived_at.is_(None),
        )
        .with_for_update(of=t.repository_binding)
    ).first()


def record_merged(
    conn: Connection,
    request_row: Row[Any],
    *,
    sha: str,
    source: Literal["aegisflow", "external"],
    verification: Literal["verified", "external_unverified"],
    at: datetime,
    actor_id: str | None,
) -> None:
    request = request_row._mapping
    project_id, request_id = request["project_id"], request["id"]
    current = conn.execute(
        select(t.request.c.merge, t.request.c.status).where(
            t.request.c.project_id == project_id, t.request.c.id == request_id
        )
    ).one()
    existing = current.merge
    if existing and existing.get("state") == "merged":
        if existing.get("sha") != sha:
            raise ValueError("merge_conflict")
        return
    status = next_request_status(RequestStatus(current.status), "merge")
    approval = (
        conn.execute(
            select(t.approval)
            .where(
                t.approval.c.project_id == project_id,
                t.approval.c.request_id == request_id,
                t.approval.c.gate == "pr",
                t.approval.c.decision == "approved",
                t.approval.c.active.is_(True),
            )
            .order_by(t.approval.c.decided_at.desc())
            .limit(1)
        )
        .mappings()
        .first()
    )
    if source == "aegisflow" and approval is None:
        raise ValueError("approval_required")
    receipt = None
    if approval is not None and (source == "aegisflow" or verification == "verified"):
        record = SystemRecord(
            kind="merge_receipt",
            record_id=uuid4().hex,
            project_id=project_id,
            request_id=request_id,
            stage_run_id=approval["gate_run_id"],
            revision=approval["revision"],
            digest=approval["digest"],
            producer="worker",
            actor_id=approval["actor_id"],
            authorized_actor_id=approval["actor_id"],
            gate_run_id=approval["gate_run_id"],
            active=True,
        )
        receipt = record.model_dump(mode="json")
        conn.execute(
            insert(t.system_record).values(
                project_id=project_id,
                id=record.record_id,
                request_id=request_id,
                kind=record.kind,
                producer=record.producer,
                payload=receipt,
            )
        )
    if receipt is not None and approval is not None and verification == "verified":
        conn.execute(
            update(t.gate)
            .where(
                t.gate.c.project_id == project_id,
                t.gate.c.request_id == request_id,
                t.gate.c.gate_run_id == approval["gate_run_id"],
                t.gate.c.closed_at.is_(None),
            )
            .values(closed_at=at)
        )
    state = MergeState(
        state="merged",
        sha=sha,
        receipt=receipt,
        checked_at=at.isoformat(),
        source=source,
        verification=verification,
    )
    conn.execute(
        update(t.request)
        .where(t.request.c.project_id == project_id, t.request.c.id == request_id)
        .values(merge=state.to_row(), status=status, updated_at=at, revision=t.request.c.revision + 1)
    )
    scaffold_repo = conn.scalar(
        select(t.repository_binding.c.id)
        .join(t.bootstrap_link, t.bootstrap_link.c.project_id == t.repository_binding.c.project_id)
        .join(t.bootstrap_operation, t.bootstrap_operation.c.intent_id == t.bootstrap_link.c.intent_id)
        .where(
            t.bootstrap_link.c.project_id == project_id,
            t.bootstrap_link.c.request_id == request_id,
            t.repository_binding.c.archived_at.is_(None),
            t.bootstrap_operation.c.kind == "create_seed",
            t.bootstrap_operation.c.status == "confirmed",
            t.bootstrap_operation.c.receipt["commit_sha"].astext == t.repository_binding.c.remote_sha,
        )
    )
    if scaffold_repo is not None:
        from aegisflow.orchestration.code_graph import queue

        queue(conn, project_id, scaffold_repo, sha, "base_moved", observed_default=True)
    wake_dependents(conn, project_id, request_id, "merged")
    append_event(
        conn,
        project_id,
        "request.merged",
        {"requestId": request_id, "sha": sha, "source": source},
        actor_id=actor_id,
    )


def intent_blockers(conn, request, row, binding, settings):
    if (
        request.status != "pr_open"
        or request.head_sha != row.head_sha
        or request.base_sha != row.base_sha
        or (request.merge or {}).get("state") != "waiting_github"
    ):
        return ("approval_invalid",)
    if (
        binding.status != "ready"
        or binding.archived_at is not None
        or not binding.permissions.get("can_push")
        or not binding.permissions.get("can_read")
        or binding.github_repo_id != row.receipt["github_repo_id"]
        or binding.default_branch != row.receipt["base_branch"]
        or Remote.from_identity(binding.identity).slug != f"{row.receipt['owner']}/{row.receipt['name']}"
    ):
        return ("repository_unavailable",)
    current = conn.execute(
        select(t.external_operation).where(
            t.external_operation.c.project_id == row.project_id,
            t.external_operation.c.id == row.id,
            t.external_operation.c.kind == "pull_request",
            t.external_operation.c.status == "confirmed",
            t.external_operation.c.head_sha == request.head_sha,
        )
    ).first()
    if current is None or current.receipt != row.receipt:
        return ("approval_invalid",)
    if conn.scalar(select(t.service_state.c.paused)):
        return ("service_paused",)
    gate = conn.execute(
        select(t.gate)
        .join(
            t.stage_run,
            and_(t.stage_run.c.project_id == t.gate.c.project_id, t.stage_run.c.id == t.gate.c.gate_run_id),
        )
        .where(
            t.gate.c.project_id == row.project_id,
            t.gate.c.request_id == row.request_id,
            t.gate.c.kind == "pr",
        )
        .order_by(t.stage_run.c.seq.desc())
        .limit(1)
    ).first()
    # Không so revision của request: tạm dừng rồi chạy tiếp làm nó tăng mà nội dung đã duyệt không đổi.
    if gate is None:
        return ("approval_invalid",)
    approval = conn.execute(
        select(t.approval).where(
            t.approval.c.project_id == row.project_id,
            t.approval.c.request_id == row.request_id,
            t.approval.c.gate_run_id == gate.gate_run_id,
            t.approval.c.active.is_(True),
            t.approval.c.decision == "approved",
            t.approval.c.revision == gate.target_revision,
            t.approval.c.digest == gate.digest,
            t.approval.c.evidence_digest == gate.digest,
            t.approval.c.head_sha == request.head_sha,
            t.approval.c.base_sha == request.base_sha,
            t.approval.c.target_branch == row.receipt["base_branch"],
            t.approval.c.pr_number == row.receipt["number"],
            t.approval.c.repo == f"{row.receipt['owner']}/{row.receipt['name']}",
        )
    ).first()
    if approval is None or gate.closed_at is not None:
        return ("approval_invalid",)
    if open_merge(conn, row.project_id) is not None:
        return ("merge_in_progress",)
    from aegisflow.api.decisions import approval_blockers

    return approval_blockers(conn, request, gate, settings)
