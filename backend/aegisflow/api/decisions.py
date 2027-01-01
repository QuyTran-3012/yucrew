"""Quyết định ở cổng duyệt. Luật giống fixture của web (reducer.ts, decision-rules.ts).

Trạng thái "đã quyết định" của một cổng chỉ đến từ hàng trong bảng approval, và chỉ module này ghi
hàng đó. Artifact hay system_record giống một quyết định không thay đổi gì.
"""

import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime
from functools import partial
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import Field
from sqlalchemy import Connection, Row, Table, exists, insert, select, update
from starlette.responses import Response

from aegisflow.api import outside_stacks
from aegisflow.api.commands import (
    Blocked,
    CommandContext,
    Outcome,
    Recorded,
    Stale,
    check_version,
    command_context,
    run_command,
)
from aegisflow.api.errors import ApiError
from aegisflow.api.requests import BLANK
from aegisflow.api.security import require_project
from aegisflow.api.sessions import Actor
from aegisflow.api.transitions import next_request_status
from aegisflow.context import agent_pins
from aegisflow.contracts.artifacts import (
    ArtifactError,
    ContextPack,
    Plan,
    validate_decision_file,
    validate_plan_design,
)
from aegisflow.contracts.base import Contract, Revision, digest_of
from aegisflow.contracts.entities import GateKind, RequestStatus, StageRunStatus, TaskStatus
from aegisflow.db.tables import (
    approval,
    artifact,
    attempt,
    design_thread,
    external_operation,
    gate,
    plan,
    pr_check,
    repository_binding,
    request,
    reservation,
    stage_run,
    task,
)
from aegisflow.delivery.merge_state import (
    MergeState,
    intend_close,
    merge_disabled_reasons,
    open_close,
    open_merge,
)
from aegisflow.events import append_event, enqueue
from aegisflow.manager.design_bundle import bundles, current_design
from aegisflow.orchestration.cli_scope import enabled_clis, gate_scope
from aegisflow.orchestration.registry import Registry, RegistryError, RequestFlags, Step
from aegisflow.settings import Settings

MAX_COMMENT = 10_000
_MERGE_CHECKS = ("required_suites", "branch_up_to_date", "match_head_commit", "protected_branch")

_Str = Annotated[str, Field(strict=True)]


class DecisionBody(Contract):
    gateRunId: _Str
    gate: GateKind
    revision: Revision
    digest: _Str
    decision: Literal["approve", "request_changes"]
    comment: _Str | None = None
    revise: Literal["design", "plan"] | None = None
    outsideStackChoice: Literal["continue", "change", "wait"] | None = None
    stackReplacement: Annotated[str, Field(strict=True, min_length=1, max_length=600)] | None = None


class ClosePrBody(Contract):
    gateRunId: _Str
    revision: Revision
    digest: _Str
    reason: _Str


class RecreateLibraryBody(Contract):
    revision: Revision


def missing() -> ApiError:
    """Đối tượng không tồn tại hoặc của project khác: hai trường hợp giống hệt nhau."""
    return ApiError(404, "not_found", "Not found")


def valid_text(value: str) -> bool:
    return len(value) <= MAX_COMMENT and "\x00" not in value


def lock_row(conn: Connection, table: Table, project_id: str, **where: str) -> Row[Any]:
    """Khóa FOR UPDATE đúng một hàng của project; 404 nếu không có."""
    # Postgres không nhận NUL trong text: id như vậy không thể tồn tại.
    if any("\x00" in value for value in where.values()):
        raise missing()
    conditions = [table.c[name] == value for name, value in where.items()]
    row = conn.execute(
        select(table).where(table.c.project_id == project_id, *conditions).with_for_update()
    ).first()
    if row is None:
        raise missing()
    return row


def change(conn: Connection, table: Table, row: Row[Any], **values: object) -> None:
    """Ghi một hàng đã khóa và tăng revision của nó."""
    keys = [table.c[column.name] == row._mapping[column.name] for column in table.primary_key]
    conn.execute(update(table).where(*keys).values(revision=table.c.revision + 1, **values))


def record(
    conn: Connection,
    project_id: str,
    actor: Actor,
    type: str,
    topic: str,
    dedupe: str,
    payload: Mapping[str, str],
    at: datetime,
) -> None:
    """Outbox rồi event. Gọi sau cùng: khóa bộ đếm của project là khóa cuối."""
    enqueue(conn, project_id, topic, f"{topic}:{dedupe}", payload)
    details = {"actor": actor.kind, "at": at.isoformat()}
    if "request_id" in payload:
        details["requestId"] = payload["request_id"]
    if "revise" in payload:
        details["revise"] = payload["revise"]
    append_event(conn, project_id, type, details, actor_id=actor.id)


def request_flags(row: Row[Any]) -> RequestFlags:
    return RequestFlags(
        touches_ui=row.touches_ui,
        touches_backend=row.touches_backend,
        has_approved_baseline=row.has_approved_baseline,
        design_choice=row.design_choice,
        design=row.design_scope,
        design_large=(bool(row.intake_facts.get("large")) if row.intake_facts is not None else None),
    )


def expand_tasks(
    registry: Registry, row: Row[Any], tasks: Mapping[str, Sequence[str]]
) -> tuple[tuple[Step, ...], bool]:
    """Các bước và cờ graph hợp lệ. Graph hỏng thì bỏ phụ thuộc để vẫn đọc và hủy được request;
    schedule_next và claim dựa vào cờ để chặn, không dispatch."""
    try:
        return registry.expand(row.workflow, request_flags(row), tasks), True
    except RegistryError as error:
        if error.code != "invalid_task_dependencies":
            raise
        return registry.expand(row.workflow, request_flags(row), dict.fromkeys(tasks, ())), False


def request_graph(conn: Connection, registry: Registry, row: Row[Any]) -> tuple[tuple[Step, ...], bool]:
    """Các bước của request, theo task của bản plan mới nhất, và cờ graph hợp lệ."""
    payload = conn.scalar(
        select(plan.c.payload)
        .where(plan.c.project_id == row.project_id, plan.c.request_id == row.id)
        .order_by(plan.c.version.desc())
        .limit(1)
    )
    tasks = {item["key"]: item["depends_on"] for item in (payload or {}).get("tasks", ())}
    return expand_tasks(registry, row, tasks)


def request_steps(conn: Connection, registry: Registry, row: Row[Any]) -> tuple[Step, ...]:
    return request_graph(conn, registry, row)[0]


def step_values(steps: tuple[Step, ...], start: int) -> dict[str, object]:
    """cursor và current_stage_id của bước đầu tiên không bị bỏ qua, tính từ `start`."""
    for index in range(start, len(steps)):
        if not steps[index].skipped:
            return {"cursor": index, "current_stage_id": steps[index].stage_id}
    return {"cursor": len(steps), "current_stage_id": None}


def _latest_artifacts(conn: Connection, request_row: Row[Any]) -> dict[str, Any]:
    """Artifact mới nhất theo loại. Trừ design_check, chỉ tính bản của đúng head đang xét."""
    columns = artifact.c
    query = (
        select(columns.kind, columns.id, columns.sha256, columns.head_sha, columns.content)
        .where(
            columns.project_id == request_row.project_id,
            columns.request_id == request_row.id,
            ~exists().where(
                stage_run.c.project_id == columns.project_id,
                stage_run.c.id == columns.stage_run_id,
                (stage_run.c.reason == "superseded") | (stage_run.c.status == "failed"),
            ),
            columns.kind.in_(
                ("design_check", "evidence", "verify", "security", "review", "browser_qa", "pr")
            ),
        )
        .order_by(columns.created_at, columns.revision, columns.id)
    )
    return {
        str(row.kind): row
        for row in conn.execute(query)
        if row.content is not None and (row.kind == "design_check" or row.head_sha == request_row.head_sha)
    }


def approval_blockers_from_rows(
    request_row: Row[Any],
    gate_row: Row[Any],
    latest: dict[str, Any],
    plan_digest: str | None,
    passed_checks: set[str],
    delivered: bool,
    disabled_reasons: tuple[str, ...],
    open_threads: bool,
) -> tuple[str, ...]:
    """Tính blocker từ các hàng đã tải; không phát sinh truy vấn theo từng cổng."""
    reasons = list(gate_row.blockers)
    if gate_row.kind != GateKind.PLAN:
        if gate_row.kind == GateKind.DESIGN:
            check = latest.get("design_check")
            if check is None or check.content.get("passed") is not True:
                reasons.append("design_check_required")
            if open_threads:
                reasons.append("design_threads_open")
        else:
            content = {kind: row.content for kind, row in latest.items()}
            ids = {kind: row.id for kind, row in latest.items()}
            evidence = content.get("evidence")
            if evidence is None:
                reasons.append("evidence_missing")
            else:
                expected = {
                    "head_sha": request_row.head_sha,
                    "base_sha": request_row.base_sha,
                    "plan_digest": plan_digest,
                    "verify_id": ids.get("verify"),
                    "security_id": ids.get("security"),
                    "review_id": ids.get("review"),
                }
                if request_row.touches_ui:
                    expected["browser_qa_id"] = ids.get("browser_qa")
                criteria = evidence.get("criteria")
                if (
                    any(value is None or evidence.get(name) != value for name, value in expected.items())
                    or not criteria
                    or any(c.get("result") != "pass" or not c.get("artifact_ids") for c in criteria)
                ):
                    reasons.append("evidence_stale")
            if delivered and ("evidence" not in latest or latest["evidence"].sha256 != gate_row.digest):
                reasons.append("evidence_stale")
            pr = content.get("pr")
            if (
                pr is None
                or pr.get("head_sha") != request_row.head_sha
                or pr.get("base_sha") != request_row.base_sha
                or "evidence" not in latest
                or pr.get("evidence_digest") != latest["evidence"].sha256
            ):
                reasons.append("evidence_stale")
            verify = content.get("verify") or {}
            suites = verify.get("suites")
            if (
                verify.get("passed") is not True
                or verify.get("scope") != "request"
                or verify.get("head_sha") != request_row.head_sha
                or not suites
                or any(suite.get("executed", 0) < 1 or suite.get("failed") != 0 for suite in suites)
                or any(command.get("exit_code") != 0 for command in verify.get("commands", ()))
            ):
                reasons.append("verify_required")
            security = content.get("security") or {}
            if security.get("passed") is not True or any(
                f.get("status") == "open" and f.get("severity") in ("high", "critical")
                for f in security.get("findings", ())
            ):
                reasons.append("blocking_findings")
            review = content.get("review") or {}
            if review.get("verdict") != "approve" or review.get("must_fix") != []:
                reasons.append("review_required")
            if request_row.touches_ui and (content.get("browser_qa") or {}).get("passed") is not True:
                reasons.append("browser_qa_required")
            if not passed_checks.issuperset(_MERGE_CHECKS):
                reasons.append("merge_protection_required")
            reasons.extend(disabled_reasons if delivered else ("capability_unavailable",))
    return tuple(dict.fromkeys(reasons))


def approval_blockers(
    conn: Connection, request: Row[Any], gate: Row[Any], settings: Settings
) -> tuple[str, ...]:
    """Mọi lý do chưa duyệt được cổng: `gate.blockers` đã lưu và lý do tính từ dữ liệu, không trùng.

    `request` và `gate` là hàng của hai bảng cùng tên. Chỉ đọc, gọi được trong giao dịch READ ONLY.
    """
    latest = _latest_artifacts(conn, request)
    plan_digest = conn.scalar(
        select(plan.c.digest)
        .where(plan.c.project_id == request.project_id, plan.c.request_id == request.id)
        .order_by(plan.c.version.desc())
        .limit(1)
    )
    checks = conn.execute(
        select(pr_check.c.code, pr_check.c.passed)
        .where(
            pr_check.c.project_id == request.project_id,
            pr_check.c.request_id == request.id,
            pr_check.c.head_sha == request.head_sha,
        )
        .order_by(pr_check.c.created_at, pr_check.c.id)
    ).all()
    newest = {row.code: row.passed for row in checks}
    delivered = conn.scalar(
        select(
            exists().where(
                external_operation.c.project_id == request.project_id,
                external_operation.c.request_id == request.id,
                external_operation.c.kind == "pull_request",
                external_operation.c.status == "confirmed",
                external_operation.c.head_sha == request.head_sha,
            )
        )
    )
    disabled = merge_disabled_reasons(conn, settings) if delivered else ()
    open_threads = gate.kind == GateKind.DESIGN and bool(
        conn.scalar(
            select(
                exists().where(
                    design_thread.c.project_id == request.project_id,
                    design_thread.c.request_id == request.id,
                    design_thread.c.status == "open",
                )
            )
        )
    )
    return approval_blockers_from_rows(
        request,
        gate,
        latest,
        plan_digest,
        {code for code, passed in newest.items() if passed},
        bool(delivered),
        disabled,
        open_threads,
    )


def _pr_target(conn: Connection, request_row: Row[Any], gate_row: Row[Any]) -> dict[str, object] | None:
    """Các trường PR mà quyết định ở cổng PR phải ghi lại; None nếu thiếu bất kỳ trường nào."""
    pr = _latest_artifacts(conn, request_row).get("pr")
    content = pr.content if pr else {}
    branch = conn.scalar(
        select(repository_binding.c.default_branch).where(
            repository_binding.c.project_id == request_row.project_id,
            repository_binding.c.archived_at.is_(None),
        )
    )
    target = {
        "repo": content.get("repo"),
        "pr_number": content.get("number"),
        "target_branch": branch,
        "base_sha": request_row.base_sha,
        "head_sha": request_row.head_sha,
        "evidence_digest": gate_row.digest,
    }
    return None if None in target.values() else target


def _lock_tasks(conn: Connection, project_id: str, request_id: str):
    return conn.execute(
        select(task)
        .where(task.c.project_id == project_id, task.c.request_id == request_id)
        .order_by(task.c.id)
        .with_for_update()
    ).all()


def supersede_gates(
    conn: Connection,
    request_row: Row[Any],
    kinds: tuple[GateKind, ...],
    decided_now: str | None,
    now: datetime,
    *,
    undecided_only: bool = False,
) -> None:
    """Cổng đã quyết định mất hiệu lực; cổng đang chờ đóng lại và stage run của nó bị hủy."""
    project_id = request_row.project_id
    query = select(gate).where(
        gate.c.project_id == project_id, gate.c.request_id == request_row.id, gate.c.kind.in_(kinds)
    )
    if undecided_only:
        query = query.where(
            ~exists().where(
                approval.c.project_id == gate.c.project_id, approval.c.gate_run_id == gate.c.gate_run_id
            )
        )
    gates = conn.execute(query.order_by(gate.c.gate_run_id).with_for_update()).all()
    for row in gates:
        conn.execute(
            update(approval)
            .where(approval.c.project_id == project_id, approval.c.gate_run_id == row.gate_run_id)
            .values(active=False)
        )
        if row.closed_at:
            continue
        # Cổng vừa được quyết định trong chính lệnh này đã tăng revision rồi.
        conn.execute(
            update(gate)
            .where(gate.c.project_id == project_id, gate.c.gate_run_id == row.gate_run_id)
            .values(
                revision=gate.c.revision + int(row.gate_run_id != decided_now),
                closed_at=now,
                closed_reason="superseded",
            )
        )
    waiting = conn.execute(
        select(stage_run)
        .where(
            stage_run.c.project_id == project_id,
            stage_run.c.id.in_([row.gate_run_id for row in gates]),
            stage_run.c.status == StageRunStatus.WAITING_APPROVAL,
        )
        .with_for_update()
    ).all()
    for run in waiting:
        change(conn, stage_run, run, status=StageRunStatus.CANCELLED)


def _requested_changes(
    conn: Connection,
    registry: Registry,
    request_row: Row[Any],
    kind: GateKind,
    comment: str,
    decided_now: str,
    now: datetime,
    revise: Literal["design", "plan"] = "plan",
) -> dict[str, object]:
    """Đóng các cổng bị thay thế và trả các cột của request cần đổi."""
    workflow = registry.workflows[request_row.workflow]
    steps = request_steps(conn, registry, request_row)
    if kind == GateKind.PLAN:
        supersede_gates(conn, request_row, (GateKind.DESIGN, GateKind.PR), decided_now, now)
        planner = next(
            index
            for index, step in enumerate(steps)
            if (
                any(output.name == "system_design" for output in registry.stages[step.stage_id].outputs)
                if revise == "design"
                else any(output.name == "plan" for output in registry.stages[step.stage_id].outputs)
            )
        )
        from aegisflow.api.controls import _attempts

        tasks = _lock_tasks(conn, request_row.project_id, request_row.id)
        runs = conn.execute(
            select(stage_run)
            .where(
                stage_run.c.project_id == request_row.project_id,
                stage_run.c.request_id == request_row.id,
                stage_run.c.step_index >= planner,
                stage_run.c.status.in_(("queued", "running", "waiting_approval")),
            )
            .order_by(stage_run.c.id)
            .with_for_update()
        ).all()
        for run in runs:
            change(conn, stage_run, run, status=StageRunStatus.CANCELLED, reason="superseded")
        attempts = _attempts(conn, request_row.project_id, request_row.id)
        replaced = {run.id for run in runs}
        ledger = set(
            conn.scalars(
                select(reservation.c.attempt_id).where(
                    reservation.c.project_id == request_row.project_id,
                    reservation.c.attempt_id.in_([item.id for item in attempts]),
                )
            )
        )
        affected = set()
        for item in attempts:
            if item.stage_run_id not in replaced or item.ended_at is not None:
                continue
            legacy = {}
            if item.id not in ledger:
                affected.add(item.task_id)
                legacy = {"pending_tokens": item.reserved_tokens, "reserved_tokens": None}
            change(conn, attempt, item, ended_at=now, outcome="cancelled", holds_write=False, **legacy)
        if affected:
            attempts = _attempts(conn, request_row.project_id, request_row.id)
            for item in tasks:
                if item.id not in affected:
                    continue
                own = [entry for entry in attempts if entry.task_id == item.id]
                values = {}
                for name in ("reserved_tokens", "pending_tokens"):
                    held = [entry._mapping[name] for entry in own if entry._mapping[name] is not None]
                    values[name] = sum(held) if held else None
                values["reconciled"] = values["pending_tokens"] is None
                change(conn, task, item, **values)
        conn.execute(
            update(stage_run)
            .where(
                stage_run.c.project_id == request_row.project_id,
                stage_run.c.request_id == request_row.id,
                stage_run.c.step_index >= planner,
                stage_run.c.status.in_(("succeeded", "failed")),
            )
            .values(reason="superseded", revision=stage_run.c.revision + 1)
        )
        if revise == "design":
            return step_values(steps, planner) | {
                "design_feedback": comment,
                "design_review_state": (
                    "pending"
                    if request_row.design_scope == "full"
                    or (request_row.intake_facts or {}).get("large", False)
                    else None
                ),
                "design_review_repaired_digest": None,
            }
        return step_values(steps, planner)
    supersede_gates(conn, request_row, (kind,), decided_now, now)
    first = workflow.design.stages[0] if kind == GateKind.DESIGN else workflow.per_task[0]
    values = step_values(steps, next(i for i, step in enumerate(steps) if step.stage_id == first))
    if kind == GateKind.DESIGN:
        return values | {"design_feedback": comment}
    # head_sha giữ nguyên: chỉ Worker tạo SHA mới. decide đã khóa các task này.
    for row in _lock_tasks(conn, request_row.project_id, request_row.id):
        if row.status != TaskStatus.CANCELLED:
            change(conn, task, row, status=TaskStatus.QUEUED)
    return values | {"merge": None}


def decide(
    conn: Connection,
    actor: Actor,
    payload: DecisionBody,
    *,
    registry: Registry,
    settings: Settings,
    project_id: str,
    request_id: str,
    if_match: str | None,
    now: datetime,
    agent_version: str | None = None,
) -> Outcome:
    """Một cổng nhận đúng một quyết định của chủ sở hữu, trên đúng bản họ đã xem.

    Gọi trong giao dịch của run_command, nơi phiên, quyền project và idempotency đã được kiểm.
    """
    if actor.kind != "owner":
        raise ApiError(403, "owner_required", "Only the owner can do this")
    current = lock_row(conn, request, project_id, id=request_id)
    if current.agent_version != agent_version:
        raise ApiError(409, "agent_version_changed", "Agent version changed; retry the command")
    merging = open_merge(conn, project_id)
    if merging is not None and merging.request_id == request_id:
        return Blocked(("merge_in_progress",))
    if open_close(conn, project_id, request_id) is not None:
        return Blocked(("close_in_progress",))
    if payload.gate in (GateKind.PR, GateKind.PLAN) and payload.decision == "request_changes":
        _lock_tasks(conn, project_id, request_id)  # task khóa trước cổng
    target = lock_row(
        conn,
        gate,
        project_id,
        request_id=request_id,
        gate_run_id=payload.gateRunId,
        kind=payload.gate,
    )
    failed = check_version(
        target.gate_run_id, target.revision, if_match=if_match, seen_revision=payload.revision
    )
    if failed:
        return failed
    decided = conn.execute(
        select(approval.c.id).where(
            approval.c.project_id == project_id, approval.c.gate_run_id == target.gate_run_id
        )
    ).first()
    # Chỉ cổng mới nhất cùng loại còn nhận quyết định; thứ tự theo seq của stage run.
    newest = conn.scalar(
        select(gate.c.gate_run_id)
        .join(
            stage_run,
            (stage_run.c.project_id == gate.c.project_id) & (stage_run.c.id == gate.c.gate_run_id),
        )
        .where(gate.c.project_id == project_id, gate.c.request_id == request_id, gate.c.kind == target.kind)
        .order_by(stage_run.c.seq.desc())
        .limit(1)
    )
    if decided or target.closed_at or target.digest != payload.digest or newest != target.gate_run_id:
        return Stale(target.revision)

    kind = GateKind(target.kind)
    stack_items = (
        outside_stacks.for_requests(conn, (current,)).get(current.id, ()) if kind == GateKind.PLAN else ()
    )
    stack_choice = payload.outsideStackChoice
    if stack_choice is not None:
        latest_digest = conn.scalar(
            select(plan.c.digest)
            .where(plan.c.project_id == project_id, plan.c.request_id == request_id)
            .order_by(plan.c.version.desc())
            .limit(1)
        )
        if latest_digest != target.digest:
            return Stale(target.revision)
        if target.design_bundle is not None and target.design_bundle != bundles(
            conn, ((project_id, request_id),)
        ).get((project_id, request_id), {}):
            return Blocked(("design_changed",))
    if stack_choice is not None and (kind != GateKind.PLAN or not stack_items):
        return Blocked(("not_applicable",))
    if payload.decision == "approve" and stack_items and stack_choice is None:
        return Blocked(("outside_stack_choice_required",))
    if stack_choice == "wait" and not outside_stacks.can_import(settings):
        return Blocked(("library_import_unavailable",))
    if stack_choice == "change" and not (payload.stackReplacement and payload.stackReplacement.strip(BLANK)):
        return Blocked(("stack_replacement_required",))
    if payload.stackReplacement is not None and stack_choice != "change":
        return Blocked(("not_applicable",))
    if stack_choice == "change":
        payload = payload.model_copy(
            update={"decision": "request_changes", "revise": "design", "comment": payload.stackReplacement}
        )
    elif stack_choice == "wait":
        payload = payload.model_copy(
            update={"decision": "request_changes", "revise": "plan", "comment": "library_update_required"}
        )
    approved = payload.decision == "approve"
    action = f"{'approve' if approved else 'change'}_{kind}"
    comment = payload.comment if payload.comment and payload.comment.strip(BLANK) else None
    if current.status in (RequestStatus.PAUSED, RequestStatus.CANCELLED, RequestStatus.MERGED):
        return Blocked(("not_applicable",))
    if payload.comment and not valid_text(payload.comment):
        return Blocked(("invalid_comment",))
    if not approved and comment is None:
        return Blocked(("comment_required",))
    if payload.revise is not None and (approved or kind != GateKind.PLAN):
        return Blocked(("not_applicable",))
    if (
        not approved
        and kind == GateKind.PLAN
        and current.design_choice is not None
        and current.design_scope in ("delta", "full")
        and payload.revise is None
    ):
        return Blocked(("revise_required",))
    if payload.revise == "design" and not any(
        any(output.name == "system_design" for output in registry.stages[step.stage_id].outputs)
        and not step.skipped
        for step in request_steps(conn, registry, current)
    ):
        return Blocked(("not_applicable",))
    if approved and (reasons := approval_blockers(conn, current, target, settings)):
        return Blocked(reasons)
    try:
        status = next_request_status(RequestStatus(current.status), action)
    except ValueError:
        return Blocked(("not_applicable",))
    pr_fields: dict[str, object] = {}
    if kind == GateKind.PR:
        found = _pr_target(conn, current, target)
        if found is None:
            return Blocked(("evidence_missing",))
        pr_fields = found

    scope_fields: dict[str, Any] = {}
    if approved and kind == GateKind.PLAN:
        if target.design_bundle is not None and target.design_bundle != bundles(
            conn, ((project_id, request_id),)
        ).get((project_id, request_id), {}):
            return Blocked(("design_changed",))
        latest = conn.execute(
            select(plan)
            .where(plan.c.project_id == project_id, plan.c.request_id == request_id)
            .order_by(plan.c.version.desc())
            .limit(1)
        ).first()
        if latest is None:
            return Blocked(("plan_required",))
        # A request without a design is approved as before: only a design binds the exact plan.
        designed = bool(latest.payload.get("design_digest")) or (
            current.design_choice is not None and current.design_scope in ("delta", "full")
        )
        if designed and (latest.version != target.target_revision or latest.digest != target.digest):
            return Stale(target.revision)
        if designed and target.design_bundle is not None:
            try:
                value = Plan.model_validate(latest.payload)
                if value.digest != latest.digest or digest_of(value, {"digest"}) != value.digest:
                    return Blocked(("plan_changed",))
            except (ValueError, TypeError):
                return Blocked(("plan_changed",))
        if current.design_choice is not None and current.design_scope in ("delta", "full"):
            bundle = target.design_bundle or {}
            if not bundle.get("system_design") or latest.payload.get("design_digest") != bundle.get(
                "system_design_content"
            ):
                return Blocked(("design_changed",))
            if current.design_review_state == "pending" or (
                current.design_review_state == "reviewed" and not bundle.get("system_design_review")
            ):
                return Blocked(("design_review_missing",))
            if bundle.get("system_design_review") and bundle.get("review_design_digest") != bundle.get(
                "system_design_content"
            ):
                return Blocked(("design_changed",))
            design = current_design(conn, project_id, request_id)
            context = conn.scalar(
                select(artifact.c.content)
                .join(
                    stage_run,
                    (stage_run.c.project_id == artifact.c.project_id)
                    & (stage_run.c.id == artifact.c.stage_run_id),
                )
                .where(
                    artifact.c.project_id == project_id,
                    artifact.c.request_id == request_id,
                    artifact.c.kind == "context_pack",
                    stage_run.c.status == "succeeded",
                    stage_run.c.reason.is_distinct_from("superseded"),
                )
                .order_by(artifact.c.created_at.desc(), artifact.c.revision.desc(), artifact.c.id.desc())
                .limit(1)
            )
            if design is None or context is None:
                return Blocked(("design_facts_missing",))
            try:
                accepted = Plan.model_validate(latest.payload)
                validate_plan_design(accepted, design)
                validate_decision_file(accepted, design, ContextPack.model_validate(context).tree)
            except (ArtifactError, ValueError, TypeError):
                return Blocked(("plan_design_invalid",))
        scope = gate_scope(
            conn, registry, latest, enabled_clis(conn, lock=True), config_version=agent_version
        )
        if any(target._mapping[name] != value for name, value in scope.items()):
            change(conn, gate, target, **scope)
            return Stale(target.revision + 1, commit=True)
        scope_fields = scope

    decision_id = uuid.uuid4().hex
    conn.execute(
        insert(approval).values(
            project_id=project_id,
            id=decision_id,
            request_id=request_id,
            gate_run_id=target.gate_run_id,
            gate=kind,
            target_id=request_id,
            revision=target.target_revision,
            digest=target.digest,
            design_bundle=target.design_bundle if kind == GateKind.PLAN else None,
            decision="approved" if approved else "rejected",
            actor_id=actor.id,
            comment=comment,
            decided_at=now,
            **pr_fields,
            **scope_fields,
        )
    )
    change(conn, gate, target)
    # Cổng cùng loại cũ hơn không bao giờ quyết định được nữa: đóng lại, không thì chặn retry mãi.
    supersede_gates(conn, current, (kind,), target.gate_run_id, now, undecided_only=True)
    run = lock_row(conn, stage_run, project_id, id=target.gate_run_id)
    change(conn, stage_run, run, status=StageRunStatus.SUCCEEDED if approved else StageRunStatus.FAILED)
    if approved and kind == GateKind.PR:
        values = {"merge": MergeState(state="waiting_github").to_row()}
    elif approved:
        # Stage run của bước kế do Worker (K04) tạo.
        steps = request_steps(conn, registry, current)
        at = next(i for i, s in enumerate(steps) if s.stage_id == run.stage_id and s.task_key is None)
        values = step_values(steps, at + 1)
    elif stack_choice == "wait":
        values = {}
    else:
        assert comment is not None
        values = _requested_changes(
            conn, registry, current, kind, comment, target.gate_run_id, now, payload.revise or "plan"
        )
    if stack_choice == "wait":
        from aegisflow.api.controls import _cancel_remaining

        _cancel_remaining(conn, current, now, closed_reason="library_update_required")
        status = RequestStatus.CANCELLED
        values = {"current_stage_id": None, "blocked_reason": "library_update_required"}
    if stack_choice is not None:
        values["outside_stack_choice"] = {
            "digest": target.digest,
            "choice": stack_choice,
            "replacement": payload.stackReplacement,
            "stacks": [item.model_dump(mode="json") for item in stack_items],
        }
    change(conn, request, current, status=status, updated_at=now, **values)
    record(
        conn,
        project_id,
        actor,
        "decide",
        "request.advance",
        target.gate_run_id,
        {"request_id": request_id, "gate_run_id": target.gate_run_id, "gate": kind}
        | ({"revise": payload.revise or "plan"} if not approved and kind == GateKind.PLAN else {}),
        now,
    )
    return Recorded({"decisionId": decision_id})


def _close_pr(
    project_id: str,
    request_id: str,
    body: ClosePrBody,
    conn: Connection,
    *,
    actor: Actor,
    if_match: str | None,
    now: datetime,
) -> Outcome:
    if actor.kind != "owner":
        raise ApiError(403, "owner_required", "Only the owner can do this")
    current = lock_row(conn, request, project_id, id=request_id)
    merging = open_merge(conn, project_id)
    if merging is not None and merging.request_id == request_id:
        return Blocked(("merge_in_progress",))
    if open_close(conn, project_id, request_id) is not None:
        return Blocked(("close_in_progress",))
    if not body.reason.strip(BLANK):
        return Blocked(("reason_required",))
    if not valid_text(body.reason):
        return Blocked(("invalid_comment",))
    if current.status != RequestStatus.PR_OPEN or current.base_sha is None or current.head_sha is None:
        return Blocked(("not_applicable",))
    target = lock_row(conn, gate, project_id, request_id=request_id, gate_run_id=body.gateRunId)
    if target.kind != GateKind.PR:
        return Blocked(("not_applicable",))
    failed = check_version(
        target.gate_run_id, target.revision, if_match=if_match, seen_revision=body.revision
    )
    if failed:
        return failed
    newest = conn.scalar(
        select(gate.c.gate_run_id)
        .join(
            stage_run, (stage_run.c.project_id == gate.c.project_id) & (stage_run.c.id == gate.c.gate_run_id)
        )
        .where(gate.c.project_id == project_id, gate.c.request_id == request_id, gate.c.kind == GateKind.PR)
        .order_by(stage_run.c.seq.desc())
        .limit(1)
    )
    if target.digest != body.digest or target.closed_at is not None or newest != target.gate_run_id:
        return Stale(target.revision)
    pull = conn.execute(
        select(external_operation).where(
            external_operation.c.project_id == project_id,
            external_operation.c.request_id == request_id,
            external_operation.c.kind == "pull_request",
            external_operation.c.status == "confirmed",
            external_operation.c.head_sha == current.head_sha,
        )
    ).first()
    if pull is None or pull.receipt is None:
        return Blocked(("not_applicable",))
    if conn.execute(
        select(external_operation.c.id).where(
            external_operation.c.project_id == project_id,
            external_operation.c.request_id == request_id,
            external_operation.c.kind == "close_pr",
            external_operation.c.base_sha == current.base_sha,
            external_operation.c.head_sha == current.head_sha,
            external_operation.c.status == "confirmed",
        )
    ).first():
        return Blocked(("not_applicable",))
    conn.execute(
        update(approval)
        .where(approval.c.project_id == project_id, approval.c.gate_run_id == target.gate_run_id)
        .values(active=False)
    )
    operation = intend_close(
        conn,
        project_id=project_id,
        request_id=request_id,
        base_sha=current.base_sha,
        head_sha=current.head_sha,
        receipt=pull.receipt | {"reason": body.reason, "actor_id": actor.id},
    )
    change(conn, request, current, merge=None, updated_at=now)
    record(
        conn,
        project_id,
        actor,
        "close_pr",
        "request.advance",
        operation.id,
        {"request_id": request_id, "gate_run_id": target.gate_run_id, "gate": "pr"},
        now,
    )
    return Recorded({"requestId": request_id, "revision": current.revision + 1})


router = APIRouter()


@router.post("/api/v1/projects/{project_id}/requests/{request_id}/recreate-library")
def recreate_library(
    request_id: str,
    body: RecreateLibraryBody,
    http: Request,
    ctx: Annotated[CommandContext, Depends(command_context)],
) -> Response:
    from aegisflow.api.requests import NewRequest, insert_request
    from aegisflow.context import agent_versions

    with ctx.engine.connect() as conn:
        require_project(ctx.actor, ctx.project_id, conn)
    bundle = http.app.state.agent_bundle
    prepared = agent_pins.prepare(ctx.engine, bundle)

    def handle(conn: Connection) -> Outcome:
        if ctx.actor.kind != "owner":
            raise ApiError(403, "owner_required", "Only the owner can do this")
        current = lock_row(conn, request, ctx.project_id, id=request_id)
        if failure := check_version(
            current.id, current.revision, if_match=ctx.if_match, seen_revision=body.revision
        ):
            return failure
        if not outside_stacks.can_import(http.app.state.settings):
            return Blocked(("library_import_unavailable",))
        choice = current.outside_stack_choice or {}
        if current.status != "cancelled" or choice.get("choice") != "wait":
            return Blocked(("not_applicable",))
        latest_digest = conn.scalar(
            select(plan.c.digest)
            .where(plan.c.project_id == ctx.project_id, plan.c.request_id == request_id)
            .order_by(plan.c.version.desc())
            .limit(1)
        )
        if latest_digest is None or outside_stacks.active_choice(current, latest_digest) is None:
            return Blocked(("not_applicable",))
        old = agent_versions.cached(current.agent_version) if current.agent_version else None
        if old is None and current.agent_version:
            from aegisflow.db.tables import agent_snapshot

            old = agent_versions.load(
                conn.execute(
                    select(agent_snapshot).where(agent_snapshot.c.version == current.agent_version)
                ).first()
            )
        if (
            prepared is None
            or prepared.library_policy is None
            or (
                old is not None
                and old.library_policy is not None
                and old.library_policy.library_digest == prepared.library_policy.library_digest
            )
        ):
            return Blocked(("new_library_required",))
        if choice.get("recreated_key") is not None:
            return Blocked(("not_applicable",))
        result = insert_request(
            ctx,
            prepared.registry,
            NewRequest(
                title=current.title,
                description=current.description,
                workflow=current.workflow,
                touchesUi=current.touches_ui,
                touchesBackend=current.touches_backend,
                hasApprovedBaseline=current.has_approved_baseline,
                designChoice="always",
            ),
            conn,
            bundle=bundle,
            prepared=prepared,
            generated=prepared.registry.workflows[current.workflow].generated,
            data_dir=http.app.state.settings.data_dir,
        )
        if isinstance(result, Recorded):
            change(
                conn, request, current, outside_stack_choice=choice | {"recreated_key": result.value["key"]}
            )
        return result

    return run_command(ctx, "recreate-library", f"requests/{request_id}/recreate-library", body, handle)


@router.post("/api/v1/projects/{project_id}/requests/{request_id}/approvals")
def create_approval(
    request_id: str,
    body: DecisionBody,
    http: Request,
    ctx: Annotated[CommandContext, Depends(command_context)],
) -> Response:
    with ctx.engine.connect() as conn:
        require_project(ctx.actor, ctx.project_id, conn)
    prepared = agent_pins.for_request(http.app.state.engine, ctx.project_id, request_id)
    handler = partial(
        decide,
        actor=ctx.actor,
        payload=body,
        registry=prepared.registry if prepared else http.app.state.registry,
        agent_version=prepared.version if prepared else None,
        settings=http.app.state.settings,
        project_id=ctx.project_id,
        request_id=request_id,
        if_match=ctx.if_match,
        now=ctx.sessions.clock(),
    )
    return run_command(ctx, "decide", f"requests/{request_id}/approvals", body, handler)


@router.post("/api/v1/projects/{project_id}/requests/{request_id}/close-pr")
def close_pr(
    request_id: str,
    body: ClosePrBody,
    ctx: Annotated[CommandContext, Depends(command_context)],
) -> Response:
    handler = partial(
        _close_pr,
        ctx.project_id,
        request_id,
        body,
        actor=ctx.actor,
        if_match=ctx.if_match,
        now=ctx.sessions.clock(),
    )
    return run_command(ctx, "close-pr", f"requests/{request_id}/close-pr", body, handler)
