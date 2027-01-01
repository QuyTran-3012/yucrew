"""Kiểm scope đã duyệt và ghim route trong giao dịch claim."""

from datetime import datetime, timedelta
from typing import cast
from uuid import uuid4

from sqlalchemy import Connection, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from aegisflow.api.decisions import change, request_steps
from aegisflow.db import tables as t
from aegisflow.delivery.carried_base import carried_bases
from aegisflow.events import append_event
from aegisflow.manager.plan_approval import approved_plan
from aegisflow.orchestration.cli_scope import enabled_clis, gate_scope
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.orchestration.registry import Registry
from aegisflow.orchestration.repair import manager_route_source
from aegisflow.orchestration.route_rules import Cli, pin_rules, rules_for
from aegisflow.orchestration.selector import (
    Chosen,
    ManagerWish,
    Refused,
    Wait,
    load_facts,
    load_step,
    model_defaults,
    select_route,
)


def _scope(conn, registry, request, run, task, *, lock=False):
    enabled = enabled_clis(conn, lock=lock)
    steps = request_steps(conn, registry, request)
    index = next(
        i
        for i, step in enumerate(steps)
        if step.stage_id == run.stage_id and step.task_key == (task.key if task is not None else None)
    )
    workflow = registry.workflows[request.workflow]
    after_gate = any(
        registry.stages[step.stage_id].kind == "gate" and step.stage_id in workflow.planning
        for step in steps[:index]
    )
    plan = conn.execute(
        select(t.plan)
        .where(
            t.plan.c.project_id == request.project_id,
            t.plan.c.request_id == request.id,
        )
        .order_by(t.plan.c.version.desc())
        .limit(1)
    ).first()
    version = plan.version if plan is not None else 0
    if not after_gate:
        return enabled, version
    accepted = approved_plan(conn, request.project_id, request.id, version=version)
    approval = accepted.approval if accepted is not None else None
    root = accepted.root if accepted is not None else plan
    if (
        plan is None
        or root is None
        or approval is None
        or approval.scope_digest is None
        or approval.scope_plan_version != root.version
        or approval.revision != root.version
        or (run.plan_version is not None and run.plan_version != plan.version)
    ):
        return None, version
    scope = gate_scope(
        conn, registry, root, tuple(approval.enabled_clis), config_version=approval.config_version
    )
    if scope["scope_digest"] != approval.scope_digest:
        return None, version
    # Epoch chỉ thu hồi quyền ghi của lượt cũ (`fence`); bị chặn hay tạm dừng không làm mất hiệu lực duyệt.
    made_from = conn.scalar(
        select(t.artifact.c.base_sha).where(
            t.artifact.c.project_id == request.project_id,
            t.artifact.c.request_id == request.id,
            t.artifact.c.id == plan.artifact_id,
        )
    )
    base = plan.payload.get("base_sha", made_from)
    if (
        request.base_sha is not None
        and base != request.base_sha
        and base
        not in carried_bases(
            conn,
            request.project_id,
            request.id,
        )
    ):
        return None, version
    return tuple(cli for cli in approval.enabled_clis if cli in enabled), version


def author_cli_for_stage(prior, stages, stage_id: str) -> Cli | None:
    return next(
        (
            cast(Cli, attempt.cli)
            for attempt in prior
            if attempt.reason != "superseded"
            and attempt.error_kind is None
            and attempt.status == "succeeded"
            and attempt.cli in ("claude", "codex")
            and (
                attempt.stage_id == "system_design"
                if stage_id == "system_design_review"
                else stages[attempt.stage_id].role == "developer"
            )
        ),
        None,
    )


def _preview(conn, registry, policy, request, task, run, now, *, fair=True, locked_accounts=None):
    allowed, version = _scope(conn, registry, request, run, task)
    if allowed is None:
        return Refused(reason="approval_scope"), version
    assert registry.route_rules is not None
    rules = rules_for(request, registry.route_rules)
    step = load_step(conn, request.project_id, request.id, version, run.step_index)
    prior = conn.execute(
        select(
            t.attempt.c.cli,
            t.attempt.c.error_kind,
            t.stage_run.c.stage_id,
            t.stage_run.c.task_id,
            t.stage_run.c.step_index,
            t.stage_run.c.status,
            t.stage_run.c.reason,
        )
        .join(
            t.stage_run,
            (t.stage_run.c.project_id == t.attempt.c.project_id)
            & (t.stage_run.c.id == t.attempt.c.stage_run_id),
        )
        .where(
            t.attempt.c.project_id == request.project_id,
            t.attempt.c.request_id == request.id,
            (t.stage_run.c.plan_version.is_(None)) | (t.stage_run.c.plan_version == version),
            t.attempt.c.ended_at.is_not(None),
        )
        .order_by(t.attempt.c.ended_at.desc(), t.attempt.c.id.desc())
    ).all()
    work_errors = frozenset(
        (
            "test_fail",
            "artifact_invalid",
            "scope_violation",
            "review_changes",
            "design_check_fail",
            "qa_fail",
            "design_drift",
            "security_blocked",
        )
    )
    repair = any(
        a.stage_id == run.stage_id
        and a.task_id == run.task_id
        and a.step_index == run.step_index
        and a.error_kind in work_errors
        for a in prior
    )
    if not repair:
        grants = conn.execute(
            select(t.retry_grant.c.logical_job)
            .join(
                t.stage_run,
                (t.stage_run.c.project_id == t.retry_grant.c.project_id)
                & (t.stage_run.c.id == t.retry_grant.c.stage_run_id),
            )
            .where(
                t.retry_grant.c.project_id == request.project_id,
                t.retry_grant.c.request_id == request.id,
                t.stage_run.c.stage_id == run.stage_id,
                t.stage_run.c.task_id.is_not_distinct_from(run.task_id),
                t.stage_run.c.step_index == run.step_index,
                (t.stage_run.c.plan_version.is_(None)) | (t.stage_run.c.plan_version == version),
            )
        ).scalars()
        jobs = tuple(grants)
        if jobs:
            last_attempts = conn.execute(
                select(t.attempt.c.stage_run_id, t.attempt.c.error_kind)
                .where(
                    t.attempt.c.project_id == request.project_id,
                    t.attempt.c.request_id == request.id,
                    t.attempt.c.stage_run_id.in_(jobs),
                    t.attempt.c.ended_at.is_not(None),
                )
                .order_by(t.attempt.c.ended_at.desc(), t.attempt.c.id.desc())
            )
            seen = set()
            for attempt in last_attempts:
                if attempt.stage_run_id not in seen:
                    seen.add(attempt.stage_run_id)
                    repair = repair or attempt.error_kind in work_errors
    author = author_cli_for_stage(prior, registry.stages, run.stage_id)
    defaults = model_defaults(policy)
    risk = None
    if task is not None:
        payload = conn.scalar(
            select(t.plan.c.payload).where(
                t.plan.c.project_id == request.project_id,
                t.plan.c.request_id == request.id,
                t.plan.c.version == version,
            )
        )
        risk = next(
            (item.get("risk") for item in (payload or {}).get("tasks", ()) if item["key"] == task.key), None
        )
    facts = load_facts(conn, now)
    if locked_accounts is not None:
        facts = facts.model_copy(
            update={"accounts": tuple(a for a in facts.accounts if a.id in locked_accounts)}
        )
    recovered = recovered_accounts(conn, request, run, version)
    usable = recovered | renewed_accounts(conn, request, run, version)
    step = step.model_copy(
        update={
            "tried": tuple(a for a in step.tried if (a, None) not in usable),
            "tried_pairs": tuple(pair for pair in step.tried_pairs if pair not in usable),
        }
    )
    case = conn.execute(
        select(t.manager_case).where(
            t.manager_case.c.project_id == request.project_id,
            t.manager_case.c.request_id == request.id,
            t.manager_case.c.repair_run_id == run.id,
            t.manager_case.c.action.in_(("stronger_model", "other_cli")),
        )
    ).one_or_none()
    wish = None
    if case is not None:
        source = manager_route_source(conn, case, run.stage_id, run.task_id, run.plan_version)
        wish = ManagerWish(
            action=case.action,
            cli=source.cli if source is not None else None,
            model=source.model if source is not None else None,
        )
    result = select_route(
        facts,
        step,
        rules,
        registry.stages[run.stage_id],
        risk,
        repair,
        frozenset(cast(tuple[Cli, ...], allowed)),
        frozenset(cast(tuple[Cli, ...], allowed)),
        author,
        defaults,
        now,
        stage_id=run.stage_id,
        wish=wish,
    )
    if fair and isinstance(result, Chosen) and result.probe:
        from aegisflow.orchestration.quota_wait import older_waiter

        if older_waiter(conn, request, run, result.cli, result.account_id, now) is not None:
            result = Wait(
                cli=result.cli,
                account_id=result.account_id,
                reason="quota",
                next_try_at=now + timedelta(seconds=30),
                skipped=result.skipped,
                assignment=result.assignment,
                assignment_version=result.assignment_version,
            )
    return result, version


def preview(
    conn: Connection, registry: Registry, policy: EnginePolicy, request, run, now: datetime
) -> Chosen | Wait | Refused:
    """Đọc cùng quyết định với claim, không ghi và không lấy khóa."""
    task = (
        conn.execute(
            select(t.task).where(t.task.c.project_id == request.project_id, t.task.c.id == run.task_id)
        ).first()
        if run.task_id is not None
        else None
    )
    return _preview(conn, registry, policy, request, task, run, now)[0]


def choose(
    conn: Connection, registry: Registry, policy: EnginePolicy, request, task, run, now: datetime
) -> tuple[Chosen | Wait | Refused, int]:
    enabled_clis(conn, lock=True)
    locked_accounts = set(
        conn.scalars(
            select(t.runtime_account.c.id)
            .where(t.runtime_account.c.status == "active")
            .order_by(t.runtime_account.c.id)
            .with_for_update()
        )
    )
    assert registry.route_rules is not None
    pin_rules(conn, request, registry.route_rules)
    result, version = _preview(
        conn, registry, policy, request, task, run, now, locked_accounts=locked_accounts
    )
    recovered = recovered_accounts(conn, request, run, version)
    if isinstance(result, Wait):
        # Hết quota mọi loại thì ghim loại ưu tiên (C13). Bận không ghim: bước chưa chạy vẫn chọn lại CLI.
        if result.reason == "quota":
            pin_step(conn, request, run, version, result.cli, result.account_id)
        delay = 1800 if result.reason == "quota" else 30
        change(
            conn,
            t.stage_run,
            run,
            reason="quota" if result.reason == "quota" else "busy",
            not_before=result.next_try_at or now + timedelta(seconds=delay),
        )
        table = t.logical_step_account
        conn.execute(
            update(table)
            .where(*step_key(request, run, version), table.c.waiting_since.is_(None))
            .values(waiting_since=now)
        )
    elif isinstance(result, Chosen):
        table = t.logical_step_account
        values: dict[str, object] = dict(waiting_since=None)
        if result.probe or any(
            a == result.account_id and (m is None or m == result.model) for a, m in recovered
        ):
            values["round_no"] = table.c.round_no + 1
        conn.execute(update(table).where(*step_key(request, run, version)).values(**values))
        change(conn, t.stage_run, run, reason=None, not_before=None)
    return result, version


def pin_step(conn, request, run, version, cli, account_id):
    table = t.logical_step_account
    conn.execute(
        pg_insert(table)
        .values(
            project_id=request.project_id,
            request_id=request.id,
            plan_version=version,
            step_index=run.step_index,
            stage_id=run.stage_id,
            pinned_cli=cli,
            pinned_account_id=account_id,
        )
        .on_conflict_do_update(
            index_elements=tuple(table.primary_key.columns),
            set_={"pinned_cli": cli, "pinned_account_id": account_id},
        )
    )


def decision(conn, request, run, result, now, maximum, *, attempt_id=None, rule_version=None):
    if isinstance(result, Wait):
        latest = conn.execute(
            select(t.manager_decision.c.code, t.manager_decision.c.after)
            .where(
                t.manager_decision.c.project_id == request.project_id,
                t.manager_decision.c.stage_run_id == run.id,
            )
            .order_by(t.manager_decision.c.at.desc(), t.manager_decision.c.id.desc())
            .limit(1)
        ).first()
        if (
            latest is not None
            and latest.after is not None
            and (
                latest.code == result.reason
                and latest.after.get("account_id") == result.account_id
                and latest.after.get("assignment_version") == result.assignment_version
            )
        ):
            return
    conn.execute(
        insert(t.manager_decision).values(
            project_id=request.project_id,
            request_id=request.id,
            id=uuid4().hex,
            stage_run_id=run.id,
            attempt_id=attempt_id,
            code="route_chosen" if isinstance(result, Chosen) else result.reason,
            cause="route",
            action="choose" if isinstance(result, Chosen) else "block",
            remaining_retries=max(0, maximum - request.extra_attempts),
            at=now,
            rule=None,
            before={"stage": run.stage_id, "extra_attempts": request.extra_attempts},
            after=result.model_dump(mode="json")
            | {"rule_version": rule_version, "allowed": isinstance(result, Chosen)},
        )
    )


def pin(conn, request, run, result: Chosen, version, attempt_id, expires_at, now, maximum):
    pin_step(conn, request, run, version, result.cli, result.account_id)
    if result.probe:
        conn.execute(
            update(t.runtime_account)
            .where(t.runtime_account.c.id == result.account_id)
            .values(
                probe_project_id=request.project_id,
                probe_attempt_id=attempt_id,
                probe_lease_expires_at=expires_at,
            )
        )
    decision(
        conn, request, run, result, now, maximum, attempt_id=attempt_id, rule_version=result.rule_version
    )


def step_key(request, run, version):
    table = t.logical_step_account
    return (
        table.c.project_id == request.project_id,
        table.c.request_id == request.id,
        table.c.plan_version == version,
        table.c.step_index == run.step_index,
    )


def recovered_accounts(conn, request, run, version):
    step, tried, outcome = t.logical_step_account, t.logical_step_account_tried, t.attempt_quota_outcome
    recovered = set(
        conn.execute(
            select(tried.c.account_id, tried.c.model)
            .join(
                step,
                (step.c.project_id == tried.c.project_id)
                & (step.c.request_id == tried.c.request_id)
                & (step.c.plan_version == tried.c.plan_version)
                & (step.c.step_index == tried.c.step_index)
                & (step.c.round_no == tried.c.round_no),
            )
            .join(
                outcome,
                (outcome.c.account_id == tried.c.account_id)
                & (outcome.c.recorded_at > tried.c.tried_at)
                & (outcome.c.kind == "available"),
            )
            .join(
                t.attempt,
                (t.attempt.c.project_id == outcome.c.project_id)
                & (t.attempt.c.id == outcome.c.attempt_id)
                & (tried.c.model.is_(None) | (tried.c.model == t.attempt.c.model)),
            )
            .join(
                t.runtime_account,
                (t.runtime_account.c.id == outcome.c.account_id)
                & (t.runtime_account.c.epoch == outcome.c.account_epoch),
            )
            .where(*step_key(request, run, version))
        )
    )
    # Bị từ chối vì model, sau đó model của tài khoản được kiểm đạt: cho thử lại.
    model = t.runtime_account_model
    recovered |= set(
        conn.execute(
            select(tried.c.account_id, tried.c.model)
            .join(
                step,
                (step.c.project_id == tried.c.project_id)
                & (step.c.request_id == tried.c.request_id)
                & (step.c.plan_version == tried.c.plan_version)
                & (step.c.step_index == tried.c.step_index)
                & (step.c.round_no == tried.c.round_no),
            )
            .join(
                model,
                (model.c.account_id == tried.c.account_id)
                & (model.c.model == tried.c.model)
                & (model.c.status == "available")
                & (model.c.source == "check")
                & (model.c.checked_at > tried.c.tried_at),
            )
            .where(*step_key(request, run, version))
        )
    )
    return recovered


def renewed_accounts(conn, request, run, version):
    outcome = t.attempt_quota_outcome
    refused = conn.execute(
        select(
            outcome.c.account_id,
            outcome.c.account_epoch,
            t.runtime_account.c.epoch,
            outcome.c.kind,
            t.attempt.c.model,
        )
        .join(t.runtime_account, t.runtime_account.c.id == outcome.c.account_id)
        .join(
            t.attempt,
            (t.attempt.c.project_id == outcome.c.project_id) & (t.attempt.c.id == outcome.c.attempt_id),
        )
        .join(
            t.stage_run,
            (t.stage_run.c.project_id == t.attempt.c.project_id)
            & (t.stage_run.c.id == t.attempt.c.stage_run_id),
        )
        .where(
            t.attempt.c.project_id == request.project_id,
            t.attempt.c.request_id == request.id,
            t.stage_run.c.step_index == run.step_index,
            t.stage_run.c.stage_id == run.stage_id,
            t.stage_run.c.plan_version.is_(None) | (t.stage_run.c.plan_version == version),
            outcome.c.kind.in_(("quota", "auth", "model_not_allowed")),
        )
    ).all()
    stale = {
        (row.account_id, row.model if row.kind == "model_not_allowed" else None)
        for row in refused
        if row.account_epoch != row.epoch
    }
    current = {
        (row.account_id, row.model if row.kind == "model_not_allowed" else None)
        for row in refused
        if row.account_epoch == row.epoch
    }
    return {pair for pair in stale if pair not in current and (pair[0], None) not in current}


def switch_event(conn, request, run, route, attempt_id):
    previous = conn.execute(
        select(t.attempt.c.account_id, t.attempt.c.id)
        .join(
            t.stage_run,
            (t.stage_run.c.project_id == t.attempt.c.project_id)
            & (t.stage_run.c.id == t.attempt.c.stage_run_id),
        )
        .where(
            t.attempt.c.project_id == request.project_id,
            t.attempt.c.request_id == request.id,
            t.stage_run.c.step_index == run.step_index,
            t.stage_run.c.stage_id == run.stage_id,
            t.stage_run.c.plan_version.is_not_distinct_from(run.plan_version),
            t.attempt.c.id != attempt_id,
            t.attempt.c.account_id.is_not(None),
        )
        .order_by(t.attempt.c.started_at.desc(), t.attempt.c.id.desc())
        .limit(1)
    ).first()
    if previous is None or previous.account_id == route.account_id:
        return
    reason = conn.scalar(
        select(t.attempt_quota_outcome.c.kind).where(
            t.attempt_quota_outcome.c.project_id == request.project_id,
            t.attempt_quota_outcome.c.attempt_id == previous.id,
        )
    )
    append_event(
        conn,
        request.project_id,
        "stage.account_switched",
        {
            "requestId": request.id,
            "runId": run.id,
            "attemptId": attempt_id,
            "from": previous.account_id,
            "to": route.account_id,
            "cli": route.cli,
            "reason": reason or route.reason,
        },
        actor_id=None,
    )
