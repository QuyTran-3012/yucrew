"""Cấp lease và kiểm quyền ghi trong giao dịch của bên gọi."""

from collections.abc import Collection
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal, cast
from uuid import uuid4

from sqlalchemy import Connection, Row, func, insert, or_, select

from aegisflow.api.decisions import change, request_graph, request_steps
from aegisflow.context import agent_pins
from aegisflow.context.agent_bundle import AgentVersionError
from aegisflow.contracts.base import Contract
from aegisflow.db import tables as t
from aegisflow.events import append_event
from aegisflow.manager.plan_approval import approved_plan
from aegisflow.orchestration import claim_route
from aegisflow.orchestration.attempts import unconfirmed_runtime
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.orchestration.registry import Registry, load_registry
from aegisflow.orchestration.schedule import after_merge, block_request
from aegisflow.orchestration.selector import Chosen, Refused, Wait
from aegisflow.orchestration.transitions import State, advance
from aegisflow.usage.active import active_seconds
from aegisflow.usage.funds import CallScope, lock_funds, room
from aegisflow.usage.policy import BudgetPolicy
from aegisflow.usage.reserve import reserve

_BUDGET = BudgetPolicy()

# Đọc registry trước khi có giao dịch khóa hàng.
_REGISTRY = load_registry(Path(__file__).resolve().parents[3])
type Reason = Literal[
    "done",
    "busy",
    "paused",
    "dependency",
    "gate",
    "not_queued",
    "backoff",
    "service_paused",
    "missing",
    "budget",
    "budget_time",
    "disk_low",
    "quota",
    "invalid_task_dependencies",
    "version_not_loaded",
    "agent_version_unknown",
    "reconciliation_required",
    "approval_scope",
    "api_key_not_automatic",
    "cli_not_allowed",
    "cli_not_certified",
    "no_account",
    "assignment_without_cli",
    "account_disabled",
    "needs_signin",
    "model_missing",
    "model_not_checked",
    "model_not_allowed",
    "model_off",
    "manager_no_choice",
]


class Lease(Contract):
    project_id: str
    request_id: str
    run_id: str
    attempt_id: str
    generation: int
    policy_epoch: int
    expires_at: datetime


class NotClaimed(Contract):
    reason: Reason


def _locked(
    conn: Connection, project_id: str, run_id: str, attempt_id: str | None = None, *, lock: bool = True
):
    def read(query):
        return conn.execute(query.with_for_update() if lock else query)

    request_id = conn.scalar(
        select(t.stage_run.c.request_id).where(
            t.stage_run.c.project_id == project_id, t.stage_run.c.id == run_id
        )
    )
    if request_id is None:
        return None
    request = read(
        select(t.request).where(t.request.c.project_id == project_id, t.request.c.id == request_id)
    ).first()
    if request is None:
        return None
    query = select(t.stage_run).where(t.stage_run.c.project_id == project_id, t.stage_run.c.id == run_id)
    current = conn.execute(query).first()
    if current is None or current.request_id != request.id:
        return None
    task = None
    if current.task_id is not None:
        task = read(
            select(t.task).where(
                t.task.c.project_id == project_id,
                t.task.c.request_id == request.id,
                t.task.c.id == current.task_id,
            )
        ).first()
        if task is None:
            return None
    run = read(query).first()
    if run is None or run.request_id != request.id or run.task_id != current.task_id:
        return None
    attempts = read(
        select(t.attempt)
        .where(
            t.attempt.c.project_id == project_id,
            t.attempt.c.request_id == request.id,
            or_(t.attempt.c.ended_at.is_(None), t.attempt.c.id == attempt_id),
        )
        .order_by(t.attempt.c.id)
    ).all()
    return request, task, run, attempts


def _time(conn: Connection, now: datetime | None) -> datetime:
    return now if now is not None else conn.execute(select(func.clock_timestamp())).scalar_one()


def _blocked(
    conn: Connection, request: Row[Any], task: Row[Any] | None, run: Row[Any], registry: Registry
) -> Reason | None:
    steps, valid = request_graph(conn, registry, request)
    if not valid and not after_merge(request):
        return "invalid_task_dependencies"
    index = next(
        (
            i
            for i, step in enumerate(steps)
            if step.stage_id == run.stage_id and step.task_key == (task.key if task is not None else None)
        ),
        None,
    )
    if index is None:
        return "gate"
    workflow = registry.workflows[request.workflow]
    approved = set(
        conn.scalars(
            select(t.approval.c.gate).where(
                t.approval.c.project_id == request.project_id,
                t.approval.c.request_id == request.id,
                t.approval.c.decision == "approved",
                t.approval.c.active,
            )
        )
    )
    if approved_plan(conn, request.project_id, request.id) is None:
        approved.discard("plan")
    for step in steps[: index + 1]:
        if step.skipped or registry.stages[step.stage_id].kind != "gate":
            continue
        kind = (
            "plan"
            if step.stage_id in workflow.planning
            else "design"
            if step.stage_id in workflow.design.stages
            else "pr"
        )
        if kind not in approved:
            return "gate"
    if task is not None:
        payload = conn.scalar(
            select(t.plan.c.payload)
            .where(t.plan.c.project_id == request.project_id, t.plan.c.request_id == request.id)
            .order_by(t.plan.c.version.desc())
            .limit(1)
        )
        definition = next(
            (item for item in (payload or {}).get("tasks", ()) if item["key"] == task.key), None
        )
        if definition is None:
            return "dependency"
        dependencies = set(definition["depends_on"])
        completed = set(
            conn.scalars(
                select(t.task.c.key).where(
                    t.task.c.project_id == request.project_id,
                    t.task.c.request_id == request.id,
                    t.task.c.key.in_(dependencies),
                    t.task.c.status == "completed",
                )
            )
        )
        if completed != dependencies:
            return "dependency"
    return None


def _start(conn: Connection, table, row: Row[Any], command: str) -> None:
    transition = advance(
        State(entity=table.name, status=row.status, revision=row.revision), command, row.revision
    )
    change(conn, table, row, status=transition.status)


def _refusal(conn, request, task, run, attempts, at, registry) -> Reason | None:
    if run.status in ("succeeded", "failed", "skipped", "cancelled"):
        return "done"
    if conn.scalar(select(t.service_state.c.paused).where(t.service_state.c.paused)):
        return "service_paused"
    from aegisflow.manager.independent import allowed_run

    if (
        request.status not in ("planning", "running")
        and not after_merge(request)
        and not allowed_run(conn, request, run)
    ):
        return "paused"
    if after_merge(request):
        receipt = request.merge["receipt"]
        if not isinstance(receipt, dict) or not conn.scalar(
            select(t.system_record.c.id).where(
                t.system_record.c.project_id == request.project_id,
                t.system_record.c.request_id == request.id,
                t.system_record.c.id == receipt.get("record_id"),
                t.system_record.c.kind == "merge_receipt",
                t.system_record.c.payload["active"].astext == "true",
            )
        ):
            return "gate"
        steps = request_steps(conn, registry, request)
        gate_index = next(
            (
                i
                for i, step in enumerate(steps)
                if any(
                    output.name == "merge_receipt" for output in registry.stages[step.stage_id].all_outputs
                )
            ),
            None,
        )
        if (
            gate_index is None
            or run.step_index <= gate_index
            or registry.stages[run.stage_id].write_mode != "read_only"
        ):
            return "gate"
    if run.status != "queued":
        return "not_queued"
    if run.not_before is not None and run.not_before > at:
        return "backoff"
    if any(attempt.holds_write for attempt in attempts):
        return "busy"
    if reason := _blocked(conn, request, task, run, registry):
        return reason
    return None


def claim(
    conn: Connection,
    project_id: str,
    run_id: str,
    worker_id: str,
    *,
    policy: EnginePolicy,
    now: datetime | None = None,
    budget: BudgetPolicy = _BUDGET,
    disk_low: bool = False,
    registry: Registry | None = None,
    reuse=None,
) -> Lease | NotClaimed:
    """Khóa quỹ trước request; chỉ từ chối ngân sách mới chặn request."""
    registry = registry or _REGISTRY
    if disk_low:
        return NotClaimed(reason="disk_low")
    initial = _locked(conn, project_id, run_id, lock=False)
    if initial is None:
        return NotClaimed(reason="missing")
    request, task, run, attempts = initial
    if request.agent_version is not None and request.agent_version != policy.subject_version:
        return NotClaimed(reason="version_not_loaded")
    reason = _refusal(conn, request, task, run, attempts, _time(conn, now), registry)
    # Graph/scope hỏng cần giữ khóa trước khi ghi trạng thái chặn.
    if reason and reason != "invalid_task_dependencies" and not (reason == "gate" and policy.select_accounts):
        return NotClaimed(reason=reason)
    definition = registry.stages[run.stage_id]
    workflow_budget = registry.workflows[request.workflow].budget
    tokens = definition.budget.max_tokens if definition.budget else None
    attempt_id = uuid4().hex
    funds = (
        lock_funds(
            conn,
            CallScope(
                project_id=project_id,
                request_id=request.id,
                task_id=run.task_id,
                request_limit=workflow_budget.max_tokens if workflow_budget else None,
                call_key=attempt_id,
                call_limit=tokens,
            ),
            defaults=budget,
            now=now,
        )
        if tokens is not None
        else ()
    )
    if reuse is not None:
        # Accept cùng giao dịch: giữ đủ khóa công việc theo thứ tự từ đầu.
        conn.execute(
            select(t.request.c.id)
            .where(
                t.request.c.project_id == project_id,
                t.request.c.id == request.id,
            )
            .with_for_update()
        ).all()
        for table in (t.task, t.stage_run, t.attempt):
            conn.execute(
                select(table.c.id)
                .where(
                    table.c.project_id == project_id,
                    table.c.request_id == request.id,
                )
                .order_by(table.c.id)
                .with_for_update()
            ).all()
    locked = _locked(conn, project_id, run_id)
    if locked is None:
        return NotClaimed(reason="missing")
    request, task, run, attempts = locked
    at = _time(conn, now)
    version = request.agent_version
    if version is None and policy.subject_version is not None:
        try:
            version = agent_pins.adopt(
                conn, request, agent_pins.legacy_effective(conn, policy.subject_version)
            )
        except AgentVersionError:
            block_request(conn, request, "agent_version_unknown", at)
            return NotClaimed(reason="agent_version_unknown")
    if version != policy.subject_version:
        return NotClaimed(reason="version_not_loaded")
    if reason := _refusal(conn, request, task, run, attempts, at, registry):
        if reason == "invalid_task_dependencies":
            block_request(conn, request, reason, at)
        # Giữ mã scope cũ khi quyết định đã có nhưng không còn quyền.
        if (
            reason == "gate"
            and policy.select_accounts
            and definition.kind == "llm"
            and approved_plan(conn, project_id, request.id) is None
            and conn.scalar(
                select(t.approval.c.id)
                .where(
                    t.approval.c.project_id == project_id,
                    t.approval.c.request_id == request.id,
                    t.approval.c.gate == "plan",
                    t.approval.c.active,
                    t.approval.c.decision == "approved",
                )
                .limit(1)
            )
            is not None
        ):
            block_request(conn, request, "approval_scope", at)
            return NotClaimed(reason="approval_scope")
        return NotClaimed(reason=reason)
    if unconfirmed_runtime(conn, project_id, request.id):
        if after_merge(request):
            change(conn, t.stage_run, run, status="failed", reason="reconciliation_required")
        else:
            block_request(conn, request, "reconciliation_required", at)
        return NotClaimed(reason="reconciliation_required")
    from aegisflow.execution.reuse import matches

    try:
        reused = reuse is not None and matches(conn, request, run, registry, reuse, claiming=True)
    except Exception:
        reused = False
    if reused:
        assert reuse is not None
        attempt_id = reuse.attempt_id
        tokens = None
    selecting = policy.select_accounts and definition.kind == "llm" and not reused
    cli = None if reused or selecting or definition.cli is None else definition.cli.default
    minutes = request.budget_minutes or (workflow_budget.max_minutes if workflow_budget else None)
    if minutes is not None and active_seconds(conn, project_id, request.id, at) >= minutes * 60:
        if after_merge(request):
            change(conn, t.stage_run, run, status="failed", reason="budget_time")
        else:
            block_request(conn, request, "budget_time", at)
        return NotClaimed(reason="budget_time")
    if tokens is not None and (refusal := room(funds, tokens)) is not None:
        if after_merge(request):
            change(conn, t.stage_run, run, status="failed", reason="budget")
        else:
            block_request(conn, request, "budget", at, fund=refusal.scope)
        return NotClaimed(reason="budget")
    route = None
    plan_version = 0
    if selecting:
        route, plan_version = claim_route.choose(conn, registry, policy, request, task, run, at)
        if isinstance(route, (Wait, Refused)):
            claim_route.decision(
                conn,
                request,
                run,
                route,
                at,
                registry.workflows[request.workflow].max_extra_attempts_per_request,
                rule_version=request.route_rule_version
                or (registry.route_rules.version if registry.route_rules is not None else None),
            )
        if isinstance(route, Wait):
            return NotClaimed(reason="quota" if route.reason == "quota" else "busy")
        if isinstance(route, Refused):
            if after_merge(request):
                change(conn, t.stage_run, run, status="failed", reason=route.reason)
            else:
                block_request(conn, request, route.reason, at)
            return NotClaimed(reason=cast(Reason, route.reason))
        cli = route.cli
    generation = (
        conn.scalar(
            select(func.max(t.attempt.c.generation)).where(
                t.attempt.c.project_id == project_id, t.attempt.c.stage_run_id == run_id
            )
        )
        or 0
    ) + 1
    lease = Lease(
        project_id=project_id,
        request_id=request.id,
        run_id=run_id,
        attempt_id=attempt_id,
        generation=generation,
        policy_epoch=request.policy_epoch,
        expires_at=at + timedelta(seconds=policy.lease_ttl_s),
    )
    _start(conn, t.stage_run, run, "claim")
    conn.execute(
        insert(t.attempt).values(
            project_id=project_id,
            request_id=request.id,
            stage_run_id=run_id,
            id=lease.attempt_id,
            generation=generation,
            policy_epoch=request.policy_epoch,
            cli=cli if definition.kind == "llm" else None,
            executor="machine" if reused else "unknown",
            input_artifact_ids=list(reuse.source_ids) if reused and reuse is not None else [],
            worker_id=worker_id,
            holds_write=True,
            heartbeat_at=at,
            lease_expires_at=lease.expires_at,
            started_at=at,
            subject_version=version,
            **(
                {
                    "model": route.model,
                    "account_id": route.account_id,
                    "account_epoch": route.account_epoch,
                    "route_reason": route.reason,
                    "route_rule_version": route.rule_version,
                }
                if isinstance(route, Chosen)
                else {}
            ),
        )
    )
    if isinstance(route, Chosen):
        claim_route.pin(
            conn,
            request,
            run,
            route,
            plan_version,
            lease.attempt_id,
            lease.expires_at,
            at,
            registry.workflows[request.workflow].max_extra_attempts_per_request,
        )
    if task is not None and task.status == "queued":
        _start(conn, t.task, task, "start")
    if tokens is not None:
        reserve(
            conn,
            lease.attempt_id,
            funds,
            tokens,
            project_id=project_id,
            request_id=request.id,
            attempt_id=lease.attempt_id,
            defaults=budget,
            now=at,
        )
    if isinstance(route, Chosen):
        claim_route.switch_event(conn, request, run, route, lease.attempt_id)
    append_event(
        conn,
        project_id,
        "run.claimed",
        {
            "actor": "worker",
            "at": at.isoformat(),
            "requestId": request.id,
            "runId": run_id,
            "attemptId": lease.attempt_id,
            "workerId": worker_id,
        },
        actor_id=None,
    )
    return lease


def _authority(conn: Connection, lease: Lease, now: datetime | None):
    locked = _locked(conn, lease.project_id, lease.run_id, lease.attempt_id)
    if locked is None:
        return None
    request, _, run, attempts = locked
    at = _time(conn, now)
    attempt = next((item for item in attempts if item.id == lease.attempt_id), None)
    from aegisflow.manager.independent import allowed_run

    if (
        request.id != lease.request_id
        or (
            request.status not in ("planning", "running", "paused")
            and not after_merge(request)
            and not allowed_run(conn, request, run)
        )
        or request.policy_epoch != lease.policy_epoch
        or run.status != "running"
        or attempt is None
        or attempt.stage_run_id != run.id
        or attempt.ended_at is not None
        or not attempt.holds_write
        or attempt.generation != lease.generation
        or attempt.policy_epoch != lease.policy_epoch
        or attempt.lease_expires_at is None
        or at >= attempt.lease_expires_at
    ):
        return None
    return run, attempt, at


def fence(conn: Connection, lease: Lease, *, now: datetime | None = None) -> Row[Any] | None:
    """Khóa và trả run nếu lease vẫn có quyền ghi."""
    authority = _authority(conn, lease, now)
    return authority[0] if authority is not None else None


def withdraw(conn: Connection, project_id: str, request_id: str, attempt_ids: Collection[str]) -> None:
    """Rút quyền ghi của các lượt còn chạy trong request này: epoch tăng nên `fence` từ chối chúng."""
    request = conn.execute(
        select(t.request)
        .where(t.request.c.project_id == project_id, t.request.c.id == request_id)
        .with_for_update()
    ).one()
    # Đọc sau khi khóa: lượt vừa chốt xong thì không còn gì để rút.
    running = select(t.attempt.c.id).where(
        t.attempt.c.project_id == project_id,
        t.attempt.c.request_id == request_id,
        t.attempt.c.id.in_(attempt_ids),
        t.attempt.c.ended_at.is_(None),
    )
    if conn.scalar(running.limit(1)) is not None:
        change(conn, t.request, request, policy_epoch=request.policy_epoch + 1)


def heartbeat(
    conn: Connection, lease: Lease, worker_id: str, *, policy: EnginePolicy, now: datetime | None = None
) -> datetime | None:
    """Gia hạn lượt còn quyền của đúng worker, không hồi sinh lượt hết hạn."""
    authority = _authority(conn, lease, now)
    if authority is None:
        return None
    _, attempt, at = authority
    if attempt.worker_id != worker_id:
        return None
    expires_at = at + timedelta(seconds=policy.lease_ttl_s)
    change(conn, t.attempt, attempt, heartbeat_at=at, lease_expires_at=expires_at)
    return expires_at
