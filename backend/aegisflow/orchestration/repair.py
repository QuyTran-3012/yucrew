"""Suy ra vòng sửa từ quyền thử thêm và báo cáo đã lưu."""

from sqlalchemy import select

from aegisflow.contracts.artifacts import BrowserQa, Plan, Review, Verify
from aegisflow.db import tables as t
from aegisflow.design.retest import plan_retest
from aegisflow.orchestration.verify_owner import verify_owner


def repair_round(conn, request, run):
    grant = conn.execute(
        select(t.retry_grant)
        .where(
            t.retry_grant.c.project_id == request.project_id,
            t.retry_grant.c.request_id == request.id,
            t.retry_grant.c.at <= run.queued_at,
            t.retry_grant.c.cause.not_in(("temporary", "quota")),
        )
        .order_by(t.retry_grant.c.at.desc(), t.retry_grant.c.id.desc())
        .limit(1)
    ).first()
    if grant is None or grant.cause not in ("review", "browser_qa", "fix", "owner", "manager"):
        return None

    failed = conn.execute(
        select(t.stage_run).where(
            t.stage_run.c.project_id == request.project_id,
            t.stage_run.c.request_id == request.id,
            t.stage_run.c.id == grant.logical_job,
            t.stage_run.c.status == "failed",
            t.stage_run.c.plan_version == run.plan_version,
        )
    ).first()
    if failed is None:
        return None
    cause = grant.cause
    if cause in ("owner", "manager"):
        error = conn.scalar(
            select(t.attempt.c.error_kind)
            .where(
                t.attempt.c.project_id == request.project_id,
                t.attempt.c.stage_run_id == failed.id,
            )
            .order_by(t.attempt.c.generation.desc())
            .limit(1)
        )
        cause = {"test_fail": "fix", "qa_fail": "browser_qa", "review_changes": "review"}.get(error)
    if cause not in ("fix", "browser_qa", "review") or (cause == "fix" and failed.task_id is not None):
        return None
    report = conn.execute(
        select(t.artifact).where(
            t.artifact.c.project_id == request.project_id,
            t.artifact.c.request_id == request.id,
            t.artifact.c.stage_run_id == failed.id,
            t.artifact.c.kind == ("verify" if cause == "fix" else cause),
        )
    ).first()
    if report is None or report.base_sha != request.base_sha:
        return None
    plan = conn.scalar(
        select(t.plan.c.payload).where(
            t.plan.c.project_id == request.project_id,
            t.plan.c.request_id == request.id,
            t.plan.c.version == run.plan_version,
        )
    )
    if plan is None:
        return None
    plan = Plan.model_validate(plan)
    if report.kind == "review":
        named = {item.task_key for item in Review.model_validate(report.content).must_fix}
    elif report.kind == "verify":
        owner = verify_owner(Verify.model_validate(report.content), plan)
        if owner is None:
            return None
        named = {owner}
    else:
        retest = plan_retest(BrowserQa.model_validate(report.content), plan)
        named = {key for key, failures in retest.task_keys.items() if failures}
    if grant.cause == "manager":
        ticket = conn.scalar(
            select(t.manager_case.c.ticket).where(
                t.manager_case.c.project_id == request.project_id,
                t.manager_case.c.request_id == request.id,
                t.manager_case.c.repair_run_id == grant.stage_run_id,
                t.manager_case.c.action == "back_to_task",
            )
        )
        if ticket is not None:
            named.add(ticket["target_task"])
    return grant, report, plan, named


def design_review_repair_used(request) -> bool:
    """Use the request's durable marker to prevent a repeated repair after restart."""
    return request.design_review_repaired_digest is not None


def reuse_source(conn, request, run, registry):
    from aegisflow.orchestration.outputs import accepted_outputs

    if (
        run.task_id is None
        or request.status not in ("running", "paused")
        or accepted_outputs(registry.stages[run.stage_id], request.workflow) != frozenset({"diff", "handoff"})
    ):
        return None
    round_ = repair_round(conn, request, run)
    if round_ is None:
        return None
    grant, report, plan, named = round_
    affected = set(named)
    while True:
        added = {task.key for task in plan.tasks if affected.intersection(task.depends_on)} - affected
        if not added:
            break
        affected.update(added)
    key = conn.scalar(
        select(t.task.c.key).where(t.task.c.project_id == request.project_id, t.task.c.id == run.task_id)
    )
    if key in affected:
        return None
    failed_seq = None
    if grant.cause in ("owner", "manager"):
        failed_seq = conn.scalar(
            select(t.stage_run.c.seq).where(
                t.stage_run.c.project_id == request.project_id,
                t.stage_run.c.id == grant.logical_job,
            )
        )
        if failed_seq is None:
            return None
    previous = conn.execute(
        select(t.stage_run)
        .where(
            t.stage_run.c.project_id == request.project_id,
            t.stage_run.c.request_id == request.id,
            t.stage_run.c.task_id == run.task_id,
            t.stage_run.c.stage_id == run.stage_id,
            t.stage_run.c.plan_version == run.plan_version,
            t.stage_run.c.status == "succeeded",
            t.stage_run.c.seq < failed_seq if failed_seq is not None else t.stage_run.c.queued_at < grant.at,
        )
        .order_by(t.stage_run.c.run_no.desc())
        .limit(1)
    ).first()
    if previous is None:
        return None
    latest_version = conn.scalar(
        select(t.plan.c.version)
        .where(
            t.plan.c.project_id == request.project_id,
            t.plan.c.request_id == request.id,
        )
        .order_by(t.plan.c.version.desc())
        .limit(1)
    )
    if latest_version != run.plan_version:
        return None
    artifacts = conn.execute(
        select(t.artifact).where(
            t.artifact.c.project_id == request.project_id,
            t.artifact.c.request_id == request.id,
            t.artifact.c.stage_run_id == previous.id,
            t.artifact.c.kind.in_(("diff", "handoff")),
        )
    ).all()
    by_kind = {row.kind: row for row in artifacts}
    if set(by_kind) != {"diff", "handoff"} or len(artifacts) != 2:
        return None
    diff, handoff = by_kind["diff"], by_kind["handoff"]
    if diff.attempt_id != handoff.attempt_id or diff.base_sha != request.base_sha:
        return None
    epoch = request.policy_epoch
    if grant.cause in ("owner", "manager"):
        epoch = conn.scalar(
            select(t.attempt.c.policy_epoch)
            .where(
                t.attempt.c.project_id == request.project_id,
                t.attempt.c.stage_run_id == grant.logical_job,
            )
            .order_by(t.attempt.c.generation.desc())
            .limit(1)
        )
        if epoch is None:
            return None
    attempt = conn.execute(
        select(t.attempt).where(
            t.attempt.c.project_id == request.project_id,
            t.attempt.c.id == diff.attempt_id,
            t.attempt.c.outcome == "passed",
            t.attempt.c.policy_epoch <= epoch
            if grant.cause in ("owner", "manager")
            else t.attempt.c.policy_epoch == epoch,
        )
    ).first()
    if attempt is None:
        return None
    return grant, plan, key, diff, handoff


def repair_target(conn, current, registry, *, manager=False):
    """Đích quay về khi báo cáo của bước hỏng chỉ ra task phải sửa; None là chỉ chạy lại bước đó."""
    from types import SimpleNamespace
    from typing import Any

    from pydantic import ValidationError

    from aegisflow.contracts.artifacts import ArtifactError, Plan, Verify
    from aegisflow.orchestration.commit import _repair_tasks, failure_target
    from aegisflow.orchestration.outputs import verdict
    from aegisflow.orchestration.verify_owner import verify_owner

    run = conn.execute(
        select(t.stage_run)
        .where(
            t.stage_run.c.project_id == current.project_id,
            t.stage_run.c.request_id == current.id,
            t.stage_run.c.step_index == current.cursor,
        )
        .order_by(t.stage_run.c.run_no.desc())
        .limit(1)
    ).first()
    if run is None or run.status != "failed" or (run.task_id is not None and not manager):
        return None
    latest = conn.execute(
        select(t.plan)
        .where(
            t.plan.c.project_id == current.project_id,
            t.plan.c.request_id == current.id,
        )
        .order_by(t.plan.c.version.desc())
        .limit(1)
    ).first()
    if latest is None or latest.version != run.plan_version:
        return None
    last = conn.execute(
        select(t.attempt)
        .where(
            t.attempt.c.project_id == current.project_id,
            t.attempt.c.stage_run_id == run.id,
        )
        .order_by(t.attempt.c.generation.desc())
        .limit(1)
    ).first()
    if last is None or last.outcome != "failed":
        return None
    kinds = {"qa_fail": "browser_qa", "test_fail": "verify", "review_changes": "review"}
    kind = kinds.get(last.error_kind)
    if kind is None:
        return None
    report = conn.execute(
        select(t.artifact).where(
            t.artifact.c.project_id == current.project_id,
            t.artifact.c.request_id == current.id,
            t.artifact.c.stage_run_id == run.id,
            t.artifact.c.attempt_id == last.id,
            t.artifact.c.kind == kind,
            t.artifact.c.base_sha == current.base_sha,
        )
    ).first()
    if (
        report is None
        or report.id not in (last.output_artifact_ids or ())
        or not isinstance(report.content, dict)
        or verdict({kind: report.content}) is None
    ):
        return None
    # Hai hàm chọn đích chỉ đọc loại và nội dung báo cáo.
    reports: Any = (SimpleNamespace(ref=SimpleNamespace(kind=kind), content=report.content),)
    cause = {"verify": "fix", "browser_qa": "browser_qa", "review": "review"}[kind]
    try:
        if kind == "verify":
            verify = Verify.model_validate(report.content)
            if run.task_id is None and verify_owner(verify, Plan.model_validate(latest.payload)) is None:
                return None
        elif not _repair_tasks(conn, current, reports):
            return None
        steps, target, target_task = failure_target(conn, current, run, registry, cause, reports)
    except (ArtifactError, ValidationError):
        return None
    if target is None or target_task is None:
        return None
    return run, steps, target, target_task


def manager_route_source(conn, case, stage_id, task_id, plan_version):
    """So model với lượt tạo code trước check lỗi, không lấy CLI của check hệ thống."""
    failed = conn.execute(
        select(t.attempt).where(
            t.attempt.c.project_id == case.project_id,
            t.attempt.c.request_id == case.request_id,
            t.attempt.c.id == case.attempt_id,
        )
    ).one()
    if stage_id == case.stage_id and task_id == case.task_id:
        return failed
    return conn.execute(
        select(t.attempt)
        .join(
            t.stage_run,
            (t.stage_run.c.project_id == t.attempt.c.project_id)
            & (t.stage_run.c.id == t.attempt.c.stage_run_id),
        )
        .where(
            t.stage_run.c.project_id == case.project_id,
            t.stage_run.c.request_id == case.request_id,
            t.stage_run.c.stage_id == stage_id,
            t.stage_run.c.task_id.is_not_distinct_from(task_id),
            t.stage_run.c.plan_version == plan_version,
            t.attempt.c.ended_at <= failed.ended_at,
            t.attempt.c.outcome == "passed",
            t.attempt.c.cli.is_not(None),
            t.attempt.c.model.is_not(None),
        )
        .order_by(t.stage_run.c.seq.desc(), t.attempt.c.generation.desc())
        .limit(1)
    ).first()
