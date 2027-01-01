"""Phát bước kế tiếp và thu hồi công việc của request."""

from collections.abc import Sequence
from datetime import datetime
from uuid import uuid4

from sqlalchemy import Connection, Row, exists, func, insert, select

from aegisflow.api.controls import _busy, _cancel_remaining
from aegisflow.api.decisions import change, request_flags, request_graph
from aegisflow.contracts.entities import RequestStatus
from aegisflow.db.tables import (
    approval,
    artifact,
    event,
    external_operation,
    gate,
    manager_question,
    plan,
    repository_binding,
    request,
    stage_run,
    system_record,
    task,
)
from aegisflow.events import append_event, enqueue
from aegisflow.manager.design_bundle import bundles
from aegisflow.manager.plan_approval import approved_plan
from aegisflow.orchestration.cli_scope import enabled_clis, gate_scope
from aegisflow.orchestration.learning import has_something_to_learn
from aegisflow.orchestration.outputs import available_inputs
from aegisflow.orchestration.registry import Registry, Step
from aegisflow.orchestration.transitions import next_request_status


def after_merge(request_row: Row) -> bool:
    merge = request_row.merge
    return bool(
        request_row.status == "merged"
        and merge
        and merge.get("state") == "merged"
        and merge.get("verification") == "verified"
        and isinstance(merge.get("receipt"), dict)
        and merge.get("receipt")
    )


def close_request_work(conn: Connection, request_row: Row, now: datetime) -> None:
    """Đóng cổng chưa quyết, hủy run và lượt đang chạy, thu hồi quyền ghi. Duyệt cũ giữ nguyên."""
    _cancel_remaining(conn, request_row, now, cancel_tasks=False)
    change(conn, request, request_row, policy_epoch=request_row.policy_epoch + 1, updated_at=now)


def block_request(
    conn: Connection,
    request_row: Row,
    reason: str,
    now: datetime,
    *,
    input_name: str | None = None,
    fund: str | None = None,
) -> None:
    keep_question = (
        request_row.status == "blocked"
        and request_row.blocked_reason == "manager_question"
        and conn.scalar(
            select(manager_question.c.id)
            .where(
                manager_question.c.project_id == request_row.project_id,
                manager_question.c.request_id == request_row.id,
                manager_question.c.closed_at.is_(None),
            )
            .limit(1)
        )
        is not None
    )
    close_request_work(conn, request_row, now)
    status = (
        RequestStatus.BLOCKED
        if keep_question
        else next_request_status(RequestStatus(request_row.status), "block")
    )
    change(
        conn,
        request,
        request_row,
        status=status,
        blocked_reason="manager_question" if keep_question else reason,
        previous_status=request_row.previous_status or request_row.status,
        updated_at=now,
    )
    payload = {"requestId": request_row.id, "reason": reason}
    if input_name is not None:
        payload["input"] = input_name
    if fund is not None:
        payload["fund"] = fund
    append_event(
        conn,
        request_row.project_id,
        "request.blocked",
        payload | {"actor": "worker", "at": now.isoformat()},
        actor_id=None,
    )

    if not keep_question and reason not in {"manager_fixing", "manager_question"}:
        from aegisflow.manager.question import ask_blocked_repair

        ask_blocked_repair(conn, request_row, reason, now)


def _design_approved(conn: Connection, request_row: Row) -> bool:
    return (
        conn.scalar(
            select(approval.c.id)
            .where(
                approval.c.project_id == request_row.project_id,
                approval.c.request_id == request_row.id,
                approval.c.gate == "design",
                approval.c.decision == "approved",
                approval.c.active,
            )
            .limit(1)
        )
        is not None
    )


def first_final(steps: Sequence[Step], count: int) -> int | None:
    """Bước cuối đầu tiên không bị bỏ qua, tính theo vị trí: stage cuối có thể nằm cả trong phần từng task."""
    return next((i for i in range(len(steps) - count, len(steps)) if not steps[i].skipped), None)


def plan_after_design_review(steps: Sequence[Step], review_index: int) -> int:
    """The terminal review bypass resumes at the immediately following plan stage."""
    if review_index + 1 >= len(steps):
        raise ValueError("design_review_without_plan")
    return review_index + 1


def schedule_next(
    conn: Connection,
    request_row: Row,
    *,
    registry: Registry,
    now: datetime,
    supported: frozenset[str] | None = None,
    follow_base: bool = False,
) -> tuple[str, ...]:
    """Tạo bước kế từ cursor. Bên gọi giữ khóa hàng request; gọi lại khi còn việc thì không tạo gì."""
    from aegisflow.manager.independent import schedule, waiting

    if waiting(request_row) and not request_row.draft:
        return schedule(conn, request_row, registry, now, supported)
    if request_row.draft or (
        request_row.status not in ("planning", "running", "waiting_approval", "pr_open")
        and not after_merge(request_row)
    ):
        return ()
    if request_row.merge and request_row.merge.get("state") == "waiting_github":
        return ()
    if after_merge(request_row):
        receipt = request_row.merge["receipt"]
        if not isinstance(receipt, dict) or not conn.scalar(
            select(system_record.c.id).where(
                system_record.c.project_id == request_row.project_id,
                system_record.c.request_id == request_row.id,
                system_record.c.id == receipt.get("record_id"),
                system_record.c.kind == "merge_receipt",
                system_record.c.payload["active"].astext == "true",
            )
        ):
            return ()
    if _busy(conn, request_row):
        return ()
    project_id, request_id = request_row.project_id, request_row.id
    steps, valid = request_graph(conn, registry, request_row)
    # Sau merge chỉ còn bước chỉ đọc cấp request, không phụ thuộc graph.
    if not valid and not after_merge(request_row):
        block_request(conn, request_row, "invalid_task_dependencies", now)
        return ()
    latest = conn.execute(
        select(plan)
        .where(plan.c.project_id == project_id, plan.c.request_id == request_id)
        .order_by(plan.c.version.desc())
        .limit(1)
    ).first()
    version = latest.version if latest else None
    workflow = registry.workflows[request_row.workflow]
    merge_index = next(
        (
            i
            for i, step in enumerate(steps)
            if any(output.name == "merge_receipt" for output in registry.stages[step.stage_id].all_outputs)
        ),
        None,
    )
    start = request_row.cursor
    if after_merge(request_row):
        if merge_index is None:
            return ()
        start = max(start, merge_index + 1)
    for index in range(start, len(steps)):
        step = steps[index]
        if (
            workflow.planning_when.get(step.stage_id) == "request.needs_system_design"
            and request_row.design_scope is None
        ):
            return ()
        definition = registry.stages[step.stage_id]
        if after_merge(request_row) and definition.write_mode != "read_only":
            return ()
        if (
            after_merge(request_row)
            and conn.scalar(
                select(stage_run.c.id)
                .where(
                    stage_run.c.project_id == project_id,
                    stage_run.c.request_id == request_id,
                    stage_run.c.step_index == index,
                    stage_run.c.reason.is_distinct_from("superseded"),
                )
                .limit(1)
            )
            is not None
        ):
            return ()
        task_id = None
        task_row = None
        kind = None
        digest = None
        draft_receipt = None
        if step.task_key is not None:
            if approved_plan(conn, project_id, request_id) is None:
                return ()
            task_row = conn.execute(
                select(task)
                .where(
                    task.c.project_id == project_id,
                    task.c.request_id == request_id,
                    task.c.key == step.task_key,
                )
                .with_for_update()
            ).one()
            if task_row.status == "completed":
                continue
            task_id = task_row.id

        def stop_after_merge(
            reason: str, index: int = index, step: Step = step, task_id: str | None = task_id
        ) -> None:
            run_no = (
                conn.scalar(
                    select(func.max(stage_run.c.run_no)).where(
                        stage_run.c.project_id == project_id,
                        stage_run.c.request_id == request_id,
                        stage_run.c.step_index == index,
                    )
                )
                or 0
            ) + 1
            conn.execute(
                insert(stage_run).values(
                    project_id=project_id,
                    id=uuid4().hex,
                    request_id=request_id,
                    task_id=task_id,
                    stage_id=step.stage_id,
                    scope=step.scope,
                    step_index=index,
                    run_no=run_no,
                    plan_version=version,
                    reason=reason,
                    queued_at=now,
                    revision=1,
                    status="failed",
                )
            )
            change(conn, request, request_row, cursor=index, current_stage_id=step.stage_id, updated_at=now)

        skip_learning = (
            after_merge(request_row)
            and any(output.name == "lessons" for output in definition.all_outputs)
            and not step.skipped
            and not has_something_to_learn(conn, project_id, request_id)
        )
        skipped = step.skipped or skip_learning
        if skipped:
            existing = conn.scalar(
                select(stage_run.c.id).where(
                    stage_run.c.project_id == project_id,
                    stage_run.c.request_id == request_id,
                    stage_run.c.step_index == index,
                    stage_run.c.plan_version.is_not_distinct_from(version),
                    stage_run.c.status == "skipped",
                )
            )
            if existing:
                continue
        else:
            if (
                follow_base
                and index == first_final(steps, len(workflow.final.stages))
                and request_row.status == "running"
            ):
                remote = conn.scalar(
                    select(repository_binding.c.remote_sha).where(
                        repository_binding.c.project_id == project_id,
                        repository_binding.c.status == "ready",
                        repository_binding.c.archived_at.is_(None),
                    )
                )
                if remote is not None and request_row.base_sha != remote:
                    if request_row.cursor != index or request_row.current_stage_id is not None:
                        change(
                            conn, request, request_row, cursor=index, current_stage_id=None, updated_at=now
                        )
                    return ()
            if definition.kind != "gate" and supported is not None and step.stage_id not in supported:
                if after_merge(request_row):
                    stop_after_merge("unsupported_stage")
                else:
                    block_request(conn, request_row, "unsupported_stage", now)
                return ()
            if definition.kind != "gate":
                kinds = conn.scalars(
                    select(artifact.c.kind).where(
                        artifact.c.project_id == project_id,
                        artifact.c.request_id == request_id,
                        ~exists().where(
                            stage_run.c.project_id == artifact.c.project_id,
                            stage_run.c.id == artifact.c.stage_run_id,
                            (stage_run.c.reason == "superseded") | (stage_run.c.status == "failed"),
                        ),
                    )
                )
                available = available_inputs(
                    registry,
                    workflow.name,
                    request_flags(request_row),
                    set(kinds) | ({"merge_receipt"} if after_merge(request_row) else set()),
                    in_final=index >= len(steps) - len(workflow.final.stages),
                    design_approved=_design_approved(conn, request_row),
                )
                for name in definition.inputs:
                    if name.split(".")[0] not in available and name not in definition.optional_inputs:
                        if after_merge(request_row):
                            stop_after_merge("input_missing")
                        else:
                            block_request(conn, request_row, "input_missing", now, input_name=name)
                        return ()
            else:
                kind = (
                    "plan"
                    if step.stage_id in workflow.planning
                    else "design"
                    if step.stage_id in workflow.design.stages
                    else "pr"
                )
                if kind == "pr" and request_row.head_sha is not None:
                    delivered = conn.execute(
                        select(external_operation.c.receipt)
                        .where(
                            external_operation.c.project_id == project_id,
                            external_operation.c.request_id == request_id,
                            external_operation.c.kind == "pull_request",
                            external_operation.c.status == "confirmed",
                            external_operation.c.head_sha == request_row.head_sha,
                        )
                        .order_by(external_operation.c.created_at.desc(), external_operation.c.id.desc())
                        .limit(1)
                    ).first()
                    if delivered is not None:
                        already = conn.scalar(
                            select(event.c.stream_seq)
                            .where(
                                event.c.project_id == project_id,
                                event.c.type == "delivery.draft_ready",
                                event.c.payload["requestId"].astext == request_id,
                                event.c.payload["headSha"].astext == request_row.head_sha,
                            )
                            .limit(1)
                        )
                        if already is None:
                            draft_receipt = delivered.receipt if isinstance(delivered.receipt, dict) else {}
                digest = latest.digest if kind == "plan" and latest else None
                if kind != "plan":
                    digest = conn.scalar(
                        select(artifact.c.sha256)
                        .where(
                            artifact.c.project_id == project_id,
                            artifact.c.request_id == request_id,
                            artifact.c.kind == ("design_check" if kind == "design" else "evidence"),
                            ~exists().where(
                                stage_run.c.project_id == artifact.c.project_id,
                                stage_run.c.id == artifact.c.stage_run_id,
                                (stage_run.c.reason == "superseded") | (stage_run.c.status == "failed"),
                            ),
                        )
                        .order_by(
                            artifact.c.created_at.desc(), artifact.c.revision.desc(), artifact.c.id.desc()
                        )
                        .limit(1)
                    )
                if digest is None or version is None:
                    block_request(conn, request_row, "input_missing", now, input_name=kind)
                    return ()
        run_no = (
            conn.scalar(
                select(func.max(stage_run.c.run_no)).where(
                    stage_run.c.project_id == project_id,
                    stage_run.c.request_id == request_id,
                    stage_run.c.step_index == index,
                )
            )
            or 0
        ) + 1
        run_id = uuid4().hex
        conn.execute(
            insert(stage_run).values(
                project_id=project_id,
                id=run_id,
                request_id=request_id,
                task_id=task_id,
                stage_id=step.stage_id,
                scope=step.scope,
                step_index=index,
                run_no=run_no,
                plan_version=version,
                reason="nothing_to_learn" if skip_learning else step.reason,
                queued_at=now,
                revision=1,
                status="skipped"
                if skipped
                else "waiting_approval"
                if definition.kind == "gate"
                else "queued",
            )
        )
        if skipped:
            continue
        status = request_row.status
        if definition.kind == "gate":
            conn.execute(
                insert(gate).values(
                    project_id=project_id,
                    gate_run_id=run_id,
                    request_id=request_id,
                    kind=kind,
                    target_revision=version,
                    revision=1,
                    digest=digest,
                    design_bundle=(
                        bundles(conn, ((project_id, request_id),)).get((project_id, request_id), {})
                        if kind == "plan"
                        else None
                    ),
                    blockers=[],
                    opened_at=now,
                    **(
                        gate_scope(
                            conn,
                            registry,
                            latest,
                            enabled_clis(conn),
                            config_version=request_row.agent_version,
                        )
                        if kind == "plan" and latest is not None
                        else {}
                    ),
                )
            )
            if status not in ("waiting_approval", "pr_open"):
                status = next_request_status(
                    RequestStatus(status), "open_pr" if kind == "pr" else "open_gate"
                )
        elif task_row is not None and task_row.status == "planned":
            change(conn, task, task_row, status="queued")
        change(
            conn,
            request,
            request_row,
            cursor=index,
            current_stage_id=step.stage_id,
            status=status,
            updated_at=now,
        )
        if definition.kind != "gate":
            enqueue(
                conn,
                project_id,
                "stage.ready",
                f"stage.ready:{run_id}:1",
                {"run_id": run_id, "request_id": request_id, "generation": 1},
            )
        if draft_receipt is not None:
            append_event(
                conn,
                project_id,
                "delivery.draft_ready",
                {
                    "actor": "worker",
                    "at": now.isoformat(),
                    "requestId": request_id,
                    "number": draft_receipt.get("number"),
                    "headSha": request_row.head_sha,
                },
                actor_id=None,
            )
        append_event(
            conn,
            project_id,
            "gate.opened" if definition.kind == "gate" else "stage.queued",
            {"actor": "worker", "at": now.isoformat(), "requestId": request_id, "runId": run_id},
            actor_id=None,
        )
        return () if definition.kind == "gate" else (run_id,)
    if request_row.cursor != len(steps) or request_row.current_stage_id is not None:
        change(conn, request, request_row, cursor=len(steps), current_stage_id=None, updated_at=now)
    return ()
