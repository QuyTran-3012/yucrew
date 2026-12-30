"""Trạng thái giao PR theo snapshot của request."""

import re
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import ValidationError
from sqlalchemy import select

from aegisflow.api.decisions import missing
from aegisflow.api.security import require_actor, require_project
from aegisflow.api.sessions import Actor
from aegisflow.contracts.base import Contract
from aegisflow.contracts.entities import ApprovalCarryover
from aegisflow.db import tables as t
from aegisflow.delivery.merge_state import merge_disabled_reasons

router = APIRouter()
State = Literal["none", "intended", "confirmed", "failed", "unknown"]


class OperationView(Contract):
    state: State
    settledAt: datetime | None
    previousHeadSha: str | None


class MergeView(Contract):
    state: Literal["none", "waiting", "merging", "unknown", "merged"]
    sha: str | None
    source: Literal["aegisflow", "external"] | None
    verification: Literal["verified", "external_unverified"] | None
    checkedAt: datetime | None


class CloseView(Contract):
    state: Literal["none", "intended", "unknown", "confirmed", "failed"]
    code: str | None
    settledAt: datetime | None


class CarriedApprovalView(Contract):
    gate: Literal["plan", "design"]
    fromBaseSha: str
    toBaseSha: str
    changedFiles: int


class DeliveryView(Contract):
    mode: Literal["real", "simulated", "none"]
    repository: str | None
    branch: str | None
    baseSha: str | None
    headSha: str | None
    push: OperationView
    pull: OperationView
    number: int | None
    url: str | None
    reason: str | None
    mergeSupported: bool | None
    mergeReasons: tuple[str, ...]
    checkedAt: datetime | None
    merge: MergeView
    close: CloseView
    carriedApprovals: tuple[CarriedApprovalView, ...]


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value and "\x00" not in value else None


@router.get("/api/v1/projects/{project_id}/requests/{request_id}/delivery")
def delivery(
    project_id: str, request_id: str, http: Request, actor: Annotated[Actor, Depends(require_actor)]
) -> DeliveryView:
    if "\x00" in project_id or "\x00" in request_id:
        raise missing()
    with http.app.state.engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
        require_project(actor, project_id, conn)
        request = conn.execute(
            select(t.request).where(t.request.c.project_id == project_id, t.request.c.id == request_id)
        ).first()
        if request is None:
            raise missing()
        operations = conn.execute(
            select(t.external_operation)
            .where(
                t.external_operation.c.project_id == project_id,
                t.external_operation.c.request_id == request_id,
                t.external_operation.c.kind.in_(("push", "pull_request", "merge", "close_pr")),
            )
            .order_by(t.external_operation.c.created_at.desc(), t.external_operation.c.id.desc())
        ).all()
        has_artifact = (
            conn.scalar(
                select(t.artifact.c.id)
                .where(
                    t.artifact.c.project_id == project_id,
                    t.artifact.c.request_id == request_id,
                    t.artifact.c.kind == "pr",
                )
                .limit(1)
            )
            is not None
        )
        check_event = conn.execute(
            select(t.event.c.payload)
            .where(
                t.event.c.project_id == project_id,
                t.event.c.type == "delivery.checks_changed",
                t.event.c.payload["requestId"].astext == request_id,
                t.event.c.payload["headSha"].astext == request.head_sha,
            )
            .order_by(t.event.c.stream_seq.desc())
            .limit(1)
        ).scalar_one_or_none()
        close_operation = conn.execute(
            select(t.external_operation)
            .where(
                t.external_operation.c.project_id == project_id,
                t.external_operation.c.request_id == request_id,
                t.external_operation.c.kind == "close_pr",
                t.external_operation.c.head_sha == request.head_sha,
            )
            .order_by(t.external_operation.c.created_at.desc(), t.external_operation.c.id.desc())
            .limit(1)
        ).first()
        open_merge = conn.execute(
            select(t.external_operation)
            .where(
                t.external_operation.c.project_id == project_id,
                t.external_operation.c.request_id == request_id,
                t.external_operation.c.kind == "merge",
                t.external_operation.c.head_sha == request.head_sha,
                t.external_operation.c.status.in_(("intended", "unknown")),
            )
            .order_by(t.external_operation.c.created_at.desc(), t.external_operation.c.id.desc())
            .limit(1)
        ).first()
        carryover_rows = (
            conn.execute(
                select(t.approval_carryover.c.payload)
                .join(
                    t.approval,
                    (t.approval.c.project_id == t.approval_carryover.c.project_id)
                    & (t.approval.c.id == t.approval_carryover.c.approval_id),
                )
                .where(
                    t.approval.c.project_id == project_id,
                    t.approval.c.request_id == request_id,
                    t.approval.c.active,
                )
                .order_by(t.approval_carryover.c.seq)
            )
            .scalars()
            .all()
        )
        merge_disabled = merge_disabled_reasons(conn, http.app.state.settings)
        watched_reasons = (check_event or {}).get("reasons", ()) if check_event else ()
        request_merge = request.merge if isinstance(request.merge, dict) else {}
        merge_reasons = tuple(
            dict.fromkeys(
                (
                    *(merge_disabled if operations else ()),
                    *watched_reasons,
                    *request_merge.get("reasons", ()),
                )
            )
        )
        stages = tuple(
            name
            for name, stage in http.app.state.registry.stages.items()
            if any(output.name == "pr" for output in stage.all_outputs)
        )
        attempt = conn.execute(
            select(t.attempt.c.error_kind, t.stage_run.c.status)
            .join(
                t.stage_run,
                (t.stage_run.c.project_id == t.attempt.c.project_id)
                & (t.stage_run.c.id == t.attempt.c.stage_run_id),
            )
            .where(
                t.attempt.c.project_id == project_id,
                t.attempt.c.request_id == request_id,
                t.stage_run.c.stage_id.in_(stages),
            )
            .order_by(t.stage_run.c.seq.desc(), t.attempt.c.generation.desc())
            .limit(1)
        ).first()
    current = {
        kind: next(
            (
                o
                for o in operations
                if o.kind == kind and request.head_sha is not None and o.head_sha == request.head_sha
            ),
            None,
        )
        for kind in ("push", "pull_request")
    }

    def operation(kind: str) -> OperationView:
        row = current[kind]
        previous = next(
            (o.head_sha for o in operations if o.kind == kind and o.head_sha != request.head_sha), None
        )
        return OperationView(
            state=row.status if row else "none",
            settledAt=row.settled_at if row else None,
            previousHeadSha=previous,
        )

    latest = next((o for o in operations if o in current.values()), None)
    receipt = latest.receipt if latest is not None and isinstance(latest.receipt, dict) else {}
    pull = current["pull_request"]
    pull_receipt = pull.receipt if pull is not None and isinstance(pull.receipt, dict) else {}
    owner, name = _text(receipt.get("owner")), _text(receipt.get("name"))
    number = pull_receipt.get("number")
    number = number if isinstance(number, int) and not isinstance(number, bool) and number > 0 else None
    url = _text(pull_receipt.get("url"))
    if not url or not re.fullmatch(
        r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/[1-9][0-9]*", url
    ):
        url = None
    mode = "real" if operations else "simulated" if has_artifact else "none"
    merge_state = (
        "merged"
        if request_merge.get("state") == "merged"
        else "merging"
        if open_merge is not None and open_merge.status == "intended"
        else "unknown"
        if open_merge is not None
        else "waiting"
        if request_merge.get("state") == "waiting_github"
        else "none"
    )
    carryovers = []
    for payload in carryover_rows:
        try:
            item = ApprovalCarryover.model_validate(payload)
        except ValidationError:
            continue
        carryovers.append(
            CarriedApprovalView(
                gate=item.gate,
                fromBaseSha=item.from_base_sha,
                toBaseSha=item.to_base_sha,
                changedFiles=len(item.changed_paths),
            )
        )
    close_receipt = (
        close_operation.receipt
        if close_operation is not None and isinstance(close_operation.receipt, dict)
        else {}
    )
    code = (
        close_receipt.get("code")
        if close_operation is not None and close_operation.status == "failed"
        else None
    )
    code = code if isinstance(code, str) and code else None
    return DeliveryView(
        mode=mode,
        repository=f"{owner}/{name}" if owner and name else None,
        branch=_text(receipt.get("branch")),
        baseSha=latest.base_sha if latest else None,
        headSha=request.head_sha,
        push=operation("push"),
        pull=operation("pull_request"),
        number=number,
        url=url,
        reason=attempt.error_kind if attempt and attempt.status == "failed" else None,
        mergeSupported=not bool(merge_disabled) if mode == "real" else True if mode == "simulated" else None,
        mergeReasons=merge_reasons,
        checkedAt=datetime.fromisoformat(check_event["at"]) if check_event else None,
        merge=MergeView(
            state=merge_state,
            sha=request_merge.get("sha") if merge_state == "merged" else None,
            source=request_merge.get("source") if merge_state == "merged" else None,
            verification=request_merge.get("verification") if merge_state == "merged" else None,
            checkedAt=datetime.fromisoformat(request_merge["checkedAt"])
            if request_merge.get("checkedAt")
            else None,
        ),
        close=CloseView(
            state=close_operation.status if close_operation else "none",
            code=code,
            settledAt=close_operation.settled_at if close_operation else None,
        ),
        carriedApprovals=tuple(carryovers),
    )
