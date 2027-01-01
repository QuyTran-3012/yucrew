"""Chạy một stage với lease và chốt kết quả có kiểm quyền."""

import json
import logging
import re
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic
from typing import cast

from sqlalchemy import exists, func, select, text, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from aegisflow.api.artifacts import ArtifactScope, PreparedArtifact
from aegisflow.api.blobs import BlobStore
from aegisflow.api.decisions import change
from aegisflow.context.projection import mask_secrets
from aegisflow.contracts.artifacts import UNFINISHED_DIFF, ArtifactError, SystemDesign, digest_of
from aegisflow.contracts.base import canonical_json
from aegisflow.contracts.entities import ErrorKind
from aegisflow.db import tables as t
from aegisflow.delivery.carried_base import carried_bases
from aegisflow.execution.adapter import (
    DesignThreadFeedback,
    LastError,
    OwnerFeedback,
    PinnedRoute,
    StageAdapter,
    StageArtifact,
    StageInput,
    StageResult,
)
from aegisflow.execution.packages import check_outputs
from aegisflow.execution.reuse import prepare_reuse
from aegisflow.knowledge import lessons
from aegisflow.library.packages import PackageRejected
from aegisflow.manager.plan_approval import approved_plan
from aegisflow.orchestration.claim import NotClaimed, _locked, _refusal, _time, claim, fence, heartbeat
from aegisflow.orchestration.commit import (
    EvidenceRefused,
    LeaseLost,
    accept,
    fail_attempt,
    prepare_outputs,
    prepare_unfinished,
    reject_output,
    seal_evidence,
)
from aegisflow.orchestration.design_scope import pinned_has_code, refusal
from aegisflow.orchestration.outputs import accepted_outputs, evidence_error, verdict
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.orchestration.quota_outcome import record_refusal
from aegisflow.orchestration.recovery import unknown_attempt
from aegisflow.orchestration.registry import Registry
from aegisflow.orchestration.repair import repair_round
from aegisflow.orchestration.schedule import block_request
from aegisflow.orchestration.selector import effort_for_attempt
from aegisflow.usage.funds import FundsChanged
from aegisflow.usage.policy import BudgetPolicy
from aegisflow.usage.reserve import release, settle

_BUDGET = BudgetPolicy()

log = logging.getLogger(__name__)


def _owner_feedback(decisions) -> OwnerFeedback | None:
    seen = set()
    for decision in decisions:
        if decision.gate in seen:
            continue
        seen.add(decision.gate)
        if decision.decision == "rejected":
            return OwnerFeedback(gate=decision.gate, comment=decision.comment, decision_id=decision.id)
    return None


def _design_threads_at(
    conn, project_id: str, request_id: str, at: datetime
) -> tuple[DesignThreadFeedback, ...]:
    """Đọc góp ý đang mở tại thời điểm chủ sở hữu yêu cầu sửa."""
    rows = conn.execute(
        select(t.design_thread)
        .where(
            t.design_thread.c.project_id == project_id,
            t.design_thread.c.request_id == request_id,
            t.design_thread.c.created_at <= at,
            (t.design_thread.c.closed_at.is_(None)) | (t.design_thread.c.closed_at > at),
        )
        .order_by(t.design_thread.c.created_at, t.design_thread.c.id)
    ).all()
    return tuple(DesignThreadFeedback(kind=row.target_kind, id=row.target_id, text=row.body) for row in rows)


def _mark_unknown(engine, lease) -> None:
    """Lỗi sổ quỹ không được giữ run lại; sweep_unknown đánh dấu lại khoản còn held."""
    try:
        unknown_attempt(engine, lease.project_id, lease.attempt_id)
    except Exception as error:
        log.warning("usage_unknown %s", type(error).__name__)


def _forget_cli(engine, lease, result, *, preserve: bool = False) -> None:
    """Lượt mô phỏng không chạy CLI nào, nên không để lại tên CLI đã chọn lúc nhận việc."""
    if preserve or not result.receipts or any(record.provider != "simulated" for record in result.receipts):
        return
    with engine.begin() as conn:
        conn.execute(
            update(t.attempt)
            .where(
                t.attempt.c.project_id == lease.project_id,
                t.attempt.c.id == lease.attempt_id,
                t.attempt.c.route_reason.is_(None),
            )
            .values(cli=None)
        )


def _settle(engine, lease, result, stage, task_id, budget) -> None:
    if stage.budget is None or stage.budget.max_tokens is None:
        return
    if (
        result is not None
        and not result.receipts
        and (not result.model_called or (result.refusal is not None and result.usage_complete))
    ):
        try:
            with engine.begin() as conn:
                release(conn, lease.project_id, lease.attempt_id, defaults=budget)
            return
        except Exception as error:
            log.warning("usage_release %s", type(error).__name__)
    if result is not None and result.receipts:
        records = tuple(
            record.model_copy(
                update={
                    "project_id": lease.project_id,
                    "request_id": lease.request_id,
                    "task_id": task_id,
                    "stage_run_id": lease.run_id,
                    "attempt_id": lease.attempt_id,
                    "generation": lease.generation,
                    "model": record.model or stage.model_tier,
                    "cli": record.cli or (stage.cli.default if stage.cli else None),
                    "observed_at": record.observed_at or datetime.now(UTC),
                }
            )
            for record in result.receipts
        )
        for retry in range(3):
            try:
                with engine.begin() as conn:
                    settle(
                        conn,
                        lease.project_id,
                        lease.attempt_id,
                        records,
                        final=result.usage_complete,
                        defaults=budget,
                    )
                if not result.usage_complete:
                    _mark_unknown(engine, lease)
                return
            except FundsChanged:
                if retry < 2:
                    continue
            except Exception as error:
                log.warning("usage_settlement %s", type(error).__name__)
            break
    _mark_unknown(engine, lease)


def run_stage(
    engine: Engine,
    store: BlobStore,
    adapter: StageAdapter,
    registry: Registry,
    policy: EnginePolicy,
    project_id: str,
    run_id: str,
    worker_id: str,
    *,
    stop: Callable[[], bool] | None = None,
    budget: BudgetPolicy = _BUDGET,
    disk_low: bool = False,
    context_config=None,
    settings=None,
    claim_gate: Callable[[], AbstractContextManager] = nullcontext,
) -> str:
    reuse = (
        None
        if disk_low
        else prepare_reuse(
            engine,
            store,
            registry,
            project_id,
            run_id,
            getattr(getattr(adapter, "settings", None), "data_dir", store.root),
        )
    )

    def claim_run(conn, candidate=None):
        return claim(
            conn,
            project_id,
            run_id,
            worker_id,
            policy=policy,
            budget=budget,
            disk_low=disk_low,
            registry=registry,
            reuse=candidate,
        )

    if reuse is not None and any(item.ref.kind == "intake_facts" for item in reuse.outputs):
        reuse = None
    with claim_gate() as allowed, engine.begin() as conn:
        if allowed is False:
            return "busy"
        initial = _locked(conn, project_id, run_id, lock=False)
        if initial is not None:
            request, _, run, _ = initial
            workflow = registry.workflows[request.workflow]
            if (
                registry.stages[run.stage_id].kind == "llm"
                and run.stage_id in workflow.planning
                and not workflow.generated
                and request.design_choice is not None
                and (request.design_choice == "skip" or request.workflow in ("bugfix", "small-change"))
            ):
                data_dir = getattr(getattr(adapter, "settings", None), "data_dir", store.root)
                code = pinned_has_code(conn, request, data_dir)
                denied = refusal(request.workflow, request.design_choice or "auto", code)
                locked = _locked(conn, project_id, run_id) if denied else None
                if locked is not None:
                    request, task, run, attempts = locked
                    at = _time(conn, None)
                    if _refusal(conn, request, task, run, attempts, at, registry) is None:
                        code = pinned_has_code(conn, request, data_dir)
                        reason = refusal(
                            request.workflow,
                            request.design_choice or "auto",
                            code,
                            generated=registry.workflows[request.workflow].generated,
                        )
                        if reason is not None:
                            block_request(conn, request, reason, at)
                            return reason
                    return "busy"
        if settings is not None:
            from aegisflow.api.commands import lock_key
            from aegisflow.effective_settings import effective
            from aegisflow.usage.policy_rows import policy_lock

            policy_lock(conn)
            for key in (
                "code_map_prompt",
                "code_map_prompt_tokens",
                "dependencies",
                "knowledge",
                "language",
                "previews",
                "timezone",
            ):
                conn.execute(
                    text("SELECT pg_advisory_xact_lock_shared(:lock)"),
                    {"lock": lock_key("settings", "", "setting", key)},
                )
            snapshot = effective(conn, settings)
            select_settings = getattr(adapter, "with_settings", None)
            if callable(select_settings):
                adapter = cast(StageAdapter, select_settings(snapshot))
        if reuse is not None and not (stop is not None and stop()):
            try:
                # Lỗi tối ưu hoàn tác cả claim, không tạo thêm attempt hỏng.
                with conn.begin_nested():
                    lease = claim_run(conn, reuse)
                    if not isinstance(lease, NotClaimed) and lease.attempt_id == reuse.attempt_id:
                        try:
                            accept(
                                conn,
                                lease,
                                reuse.outputs,
                                registry=registry,
                                head_sha=reuse.head_sha,
                                policy=policy,
                                reuse=reuse,
                            )
                        except LeaseLost:
                            reject_output(conn, lease, "lease_lost")
                            return "rejected"
                        return "accepted"
            except Exception as error:
                log.warning("reuse_failed %s", type(error).__name__)
                lease = claim_run(conn)
        else:
            lease = claim_run(conn)
    if isinstance(lease, NotClaimed):
        return lease.reason
    done, lost = Event(), Event()
    deadline: float | None = None
    timeout_reached = False
    settled = False
    result: StageResult | None = None
    stage = None
    prepared: tuple[PreparedArtifact, ...] = ()
    unfinished: PreparedArtifact | None = None
    task_id = None

    def timed_out() -> bool:
        return timeout_reached or (deadline is not None and monotonic() >= deadline)

    def renew() -> None:
        deadline = monotonic() + policy.lease_ttl_s
        while not done.wait(policy.heartbeat_s):
            try:
                with engine.begin() as conn:
                    expires = heartbeat(conn, lease, worker_id, policy=policy)
                if expires is None:
                    lost.set()
                    return
                deadline = monotonic() + policy.lease_ttl_s
            except Exception:
                if monotonic() >= deadline:
                    lost.set()
                    return

    def stopped() -> bool:
        return timed_out() or lost.is_set() or (stop is not None and stop())

    thread = Thread(target=renew, daemon=True)
    thread.start()
    stage_id = None
    try:
        with engine.connect() as conn:
            request = conn.execute(
                select(t.request).where(
                    t.request.c.project_id == project_id, t.request.c.id == lease.request_id
                )
            ).one()
            run = conn.execute(
                select(t.stage_run).where(t.stage_run.c.project_id == project_id, t.stage_run.c.id == run_id)
            ).one()
            task_key = (
                conn.scalar(
                    select(t.task.c.key).where(t.task.c.project_id == project_id, t.task.c.id == run.task_id)
                )
                if run.task_id
                else None
            )
            version = (
                conn.scalar(
                    select(func.max(t.plan.c.version)).where(
                        t.plan.c.project_id == project_id, t.plan.c.request_id == request.id
                    )
                )
                or 0
            )
            stage_id = run.stage_id
            stage = registry.stages[run.stage_id]
            task_id = run.task_id
            workflow = registry.workflows[request.workflow]
            code_present = None
            if run.stage_id == "intake" and request.design_choice is not None:
                code_present = pinned_has_code(
                    conn,
                    request,
                    getattr(getattr(adapter, "settings", None), "data_dir", store.root),
                )
                reason = "repository_base_unreadable" if code_present is None else None
                if reason is not None:
                    result = StageResult(error_kind=ErrorKind.ENVIRONMENT_MISSING, model_called=False)
                    _settle(engine, lease, result, stage, task_id, budget)
                    settled = True
                    with engine.begin() as blocked_conn:
                        fail_attempt(
                            blocked_conn,
                            lease,
                            ErrorKind.ENVIRONMENT_MISSING,
                            registry=registry,
                            policy=policy,
                            block_reason=reason,
                        )
                    return "failed"
            gates = []
            if run.stage_id in workflow.planning:
                gates.append("plan")
            if run.stage_id in workflow.design.stages:
                gates.append("design")
            if run.stage_id in (*workflow.per_task, *workflow.final.stages):
                gates.append("pr")
            decisions = conn.execute(
                select(t.approval)
                .where(
                    t.approval.c.project_id == project_id,
                    t.approval.c.request_id == request.id,
                    t.approval.c.gate.in_(gates),
                )
                .order_by(t.approval.c.decided_at.desc(), t.approval.c.id.desc())
            ).all()
            owner_feedback = _owner_feedback(decisions)
            manager_case = conn.execute(
                select(t.manager_case.c.ticket, t.manager_case.c.action).where(
                    t.manager_case.c.project_id == project_id,
                    t.manager_case.c.request_id == request.id,
                    t.manager_case.c.repair_run_id == run_id,
                )
            ).one_or_none()
            manager_ticket = manager_case.ticket if manager_case is not None else None
            manager_note = (
                mask_secrets(manager_ticket["guidance"].encode()).decode("utf-8")[:1500]
                if manager_ticket and manager_ticket.get("guidance")
                else None
            )
            previous_plan = None
            if (
                run.stage_id in workflow.planning
                and owner_feedback is not None
                and owner_feedback.gate == "plan"
            ):
                decision = next(item for item in decisions if item.id == owner_feedback.decision_id)
                payload = conn.scalar(
                    select(t.plan.c.payload).where(
                        t.plan.c.project_id == project_id,
                        t.plan.c.request_id == request.id,
                        t.plan.c.version == decision.revision,
                        t.plan.c.digest == decision.digest,
                    )
                )
                if payload is not None:
                    previous_plan = canonical_json(payload)
            if owner_feedback is not None and owner_feedback.gate == "design":
                feedback_at = next(
                    item.decided_at for item in decisions if item.id == owner_feedback.decision_id
                )
                owner_feedback = owner_feedback.model_copy(
                    update={"threads": _design_threads_at(conn, project_id, request.id, feedback_at)}
                )
            from aegisflow.manager.answer import feedback

            owner_feedback = feedback(conn, request, run) or owner_feedback
            declared = {name.split(".")[0] for name in (*stage.inputs, *stage.optional_inputs)}
            rows = conn.execute(
                select(t.artifact)
                .where(
                    t.artifact.c.project_id == project_id,
                    t.artifact.c.request_id == request.id,
                    t.artifact.c.kind.in_(declared),
                    # Task không đọc diff hay bàn giao của task khác.
                    *(
                        ((t.artifact.c.task_id.is_(None)) | (t.artifact.c.task_id == task_id),)
                        if task_id is not None
                        else ()
                    ),
                    ~exists().where(
                        t.stage_run.c.project_id == t.artifact.c.project_id,
                        t.stage_run.c.id == t.artifact.c.stage_run_id,
                        (t.stage_run.c.reason == "superseded") | (t.stage_run.c.status == "failed"),
                    ),
                )
                .order_by(
                    t.artifact.c.created_at.desc(), t.artifact.c.revision.desc(), t.artifact.c.id.desc()
                )
            ).all()
            failed_run = conn.scalar(
                select(t.retry_grant.c.logical_job)
                .where(
                    t.retry_grant.c.project_id == project_id,
                    t.retry_grant.c.request_id == request.id,
                    t.retry_grant.c.stage_run_id == run_id,
                    t.retry_grant.c.logical_job != run_id,
                )
                .order_by(t.retry_grant.c.at.desc())
                .limit(1)
            )
            if task_key is not None and accepted_outputs(stage, request.workflow) == frozenset(
                {"diff", "handoff"}
            ):
                round_ = repair_round(conn, request, run)
                if round_ is not None:
                    failed_run = round_[1].stage_run_id if task_key in round_[3] else None
            previous_attempt = (
                conn.scalar(
                    select(t.attempt.c.id)
                    .where(
                        t.attempt.c.project_id == project_id,
                        t.attempt.c.request_id == request.id,
                        t.attempt.c.stage_run_id == (run_id if lease.generation > 1 else failed_run),
                        *((t.attempt.c.generation == lease.generation - 1,) if lease.generation > 1 else ()),
                    )
                    .order_by(t.attempt.c.generation.desc())
                    .limit(1)
                )
                if lease.generation > 1 or failed_run
                else None
            )
            failure_payload = (
                conn.scalar(
                    select(t.event.c.payload)
                    .where(
                        t.event.c.project_id == project_id,
                        t.event.c.type == "stage.failed",
                        t.event.c.payload["attemptId"].astext == previous_attempt,
                    )
                    .order_by(t.event.c.stream_seq.desc())
                    .limit(1)
                )
                if previous_attempt and stage.kind == "llm"
                else None
            )
            last_error = (
                LastError.model_validate(failure_payload["cause"])
                if failure_payload and failure_payload.get("cause")
                else None
            )
            reports = (
                conn.execute(
                    select(t.artifact)
                    .where(
                        t.artifact.c.project_id == project_id,
                        t.artifact.c.request_id == request.id,
                        t.artifact.c.stage_run_id == failed_run,
                        t.artifact.c.kind != UNFINISHED_DIFF,
                    )
                    .order_by(t.artifact.c.created_at.desc())
                ).all()
                if failed_run
                else ()
            )
            prior_diff = conn.execute(
                select(t.artifact)
                .join(
                    t.attempt,
                    (t.attempt.c.project_id == t.artifact.c.project_id)
                    & (t.attempt.c.id == t.artifact.c.attempt_id),
                )
                .where(
                    t.artifact.c.project_id == project_id,
                    t.artifact.c.request_id == request.id,
                    t.artifact.c.stage_run_id
                    == (run_id if lease.generation > 1 else failed_run if manager_ticket else None),
                    t.artifact.c.kind == UNFINISHED_DIFF,
                    t.attempt.c.error_kind.in_(("quota", "auth", "timeout"))
                    if manager_ticket is None
                    else t.attempt.c.ended_at.is_not(None),
                    t.attempt.c.id == previous_attempt,
                )
                .order_by(t.artifact.c.created_at.desc(), t.artifact.c.id.desc())
                .limit(1)
            ).first()
            receipt = None
            if "merge_receipt" in declared and request.merge and request.merge.get("receipt"):
                receipt_id = request.merge["receipt"].get("record_id")
                receipt = conn.execute(
                    select(t.system_record).where(
                        t.system_record.c.project_id == project_id,
                        t.system_record.c.request_id == request.id,
                        t.system_record.c.id == receipt_id,
                        t.system_record.c.kind == "merge_receipt",
                        t.system_record.c.payload["active"].astext == "true",
                    )
                ).first()
            refined_content = None
            refined_artifact_id = None
            if "plan" in declared:
                latest_plan = conn.execute(
                    select(t.plan)
                    .where(
                        t.plan.c.project_id == project_id,
                        t.plan.c.request_id == request.id,
                    )
                    .order_by(t.plan.c.version.desc())
                    .limit(1)
                ).first()
                if latest_plan is not None and latest_plan.derived_from is not None:
                    accepted = approved_plan(conn, project_id, request.id, version=version)
                    if accepted is None:
                        raise ArtifactError("stale_revision")
                    refined_content = canonical_json(accepted.plan.payload)
                    refined_artifact_id = accepted.plan.artifact_id
            allowed_plan_bases = carried_bases(conn, project_id, request.id)
        feedback = {}
        for row in (*reports, *((prior_diff,) if prior_diff else ())):
            if row.kind in feedback:
                continue
            with store.open(row.blob_sha256) as blob:
                content = blob.read()
            if sha256(content).hexdigest() != row.sha256:
                raise ArtifactError("artifact_corrupt")
            feedback[row.kind] = StageArtifact(id=row.id, sha256=row.sha256, content=content)
        if run.stage_id == "system_design" and request.design_review_repaired_digest is not None:
            with engine.connect() as feedback_conn:
                repair_rows = feedback_conn.execute(
                    select(
                        t.artifact.c.id, t.artifact.c.blob_sha256, t.artifact.c.sha256, t.stage_run.c.stage_id
                    )
                    .join(
                        t.stage_run,
                        (t.stage_run.c.project_id == t.artifact.c.project_id)
                        & (t.stage_run.c.id == t.artifact.c.stage_run_id),
                    )
                    .where(
                        t.artifact.c.project_id == project_id,
                        t.artifact.c.request_id == request.id,
                        t.artifact.c.kind.in_(("system_design", "system_design_review")),
                        t.stage_run.c.reason == "superseded",
                    )
                    .order_by(t.stage_run.c.seq.desc(), t.artifact.c.created_at.desc())
                ).all()
            matched_design = None
            matched_review = None
            for artifact_row in repair_rows:
                with store.open(artifact_row.blob_sha256) as blob:
                    content = blob.read()
                if sha256(content).hexdigest() != artifact_row.sha256:
                    raise ArtifactError("artifact_corrupt")
                if artifact_row.stage_id == "system_design" and matched_design is None:
                    design = SystemDesign.model_validate_json(content)
                    if digest_of(design) == request.design_review_repaired_digest:
                        matched_design = StageArtifact(
                            id=artifact_row.id, sha256=artifact_row.sha256, content=content
                        )
                elif artifact_row.stage_id == "system_design_review" and matched_review is None:
                    review = json.loads(content)
                    if review.get("design_digest") == request.design_review_repaired_digest:
                        matched_review = StageArtifact(
                            id=artifact_row.id, sha256=artifact_row.sha256, content=content
                        )
                if matched_design is not None and matched_review is not None:
                    break
            if matched_design is None or matched_review is None:
                raise ArtifactError("review_repair_feedback_missing")
            feedback["system_design"] = matched_design
            feedback["system_design_review"] = matched_review
        artifacts = {}
        for row in rows:
            if row.kind in artifacts:
                continue
            with store.open(row.blob_sha256) as blob:
                content = blob.read()
            if sha256(content).hexdigest() != row.sha256:
                raise ArtifactError("artifact_corrupt")
            artifacts[row.kind] = StageArtifact(id=row.id, sha256=row.sha256, content=content)
        if "approved_system_design" in declared:
            with engine.connect() as approval_conn:
                approved_plans = approval_conn.execute(
                    select(t.plan.c.request_id, t.plan.c.payload)
                    .join(
                        t.approval,
                        (t.approval.c.project_id == t.plan.c.project_id)
                        & (t.approval.c.request_id == t.plan.c.request_id)
                        & (t.approval.c.digest == t.plan.c.digest),
                    )
                    .where(
                        t.plan.c.project_id == project_id,
                        t.approval.c.gate == "plan",
                        t.approval.c.decision == "approved",
                        t.approval.c.active,
                    )
                ).all()
                approved_designs: dict[str, set[str]] = {}
                for row in approved_plans:
                    digest = row.payload.get("design_digest") if isinstance(row.payload, dict) else None
                    if isinstance(digest, str):
                        approved_designs.setdefault(row.request_id, set()).add(digest)
                design_rows = (
                    approval_conn.execute(
                        select(t.artifact)
                        .join(
                            t.stage_run,
                            (t.stage_run.c.project_id == t.artifact.c.project_id)
                            & (t.stage_run.c.id == t.artifact.c.stage_run_id),
                        )
                        .where(
                            t.artifact.c.project_id == project_id,
                            t.artifact.c.request_id.in_(tuple(approved_designs)),
                            t.artifact.c.kind == "system_design",
                            t.stage_run.c.status == "succeeded",
                            t.stage_run.c.reason.is_distinct_from("superseded"),
                        )
                        .order_by(
                            t.artifact.c.created_at.desc(),
                            t.artifact.c.revision.desc(),
                            t.artifact.c.id.desc(),
                        )
                    ).all()
                    if approved_designs
                    else ()
                )
            for design_row in design_rows:
                with store.open(design_row.blob_sha256) as blob:
                    design_content = blob.read()
                design = SystemDesign.model_validate_json(design_content)
                if digest_of(design) in approved_designs[design_row.request_id]:
                    artifacts["approved_system_design"] = StageArtifact(
                        id=design_row.id, sha256=design_row.sha256, content=design_content
                    )
                    break
        if refined_content is not None and refined_artifact_id is not None:
            artifacts["plan"] = StageArtifact(
                id=refined_artifact_id,
                sha256=sha256(refined_content).hexdigest(),
                content=refined_content,
            )
        if receipt is not None:
            content = json.dumps(receipt.payload, sort_keys=True, separators=(",", ":")).encode()
            artifacts["merge_receipt"] = StageArtifact(
                id=receipt.id, sha256=sha256(content).hexdigest(), content=content
            )
        with engine.begin() as conn:
            if fence(conn, lease) is None:
                raise LeaseLost("lease_lost")
            attempt = conn.execute(
                select(t.attempt).where(
                    t.attempt.c.project_id == project_id, t.attempt.c.id == lease.attempt_id
                )
            ).one()
            selected_cli = attempt.cli
            if selected_cli is None and attempt.account_id is not None:
                provider = conn.scalar(
                    select(t.runtime_account.c.provider).where(t.runtime_account.c.id == attempt.account_id)
                )
                selected_cli = (
                    "claude" if provider == "anthropic" else "codex" if provider == "openai" else None
                )
            if run.stage_id == "system_design_review" and selected_cli is None:
                design_input = artifacts.get("system_design")
                if design_input is not None:
                    selected_cli = SystemDesign.model_validate_json(design_input.content).designer
            used = [item.id for name, item in artifacts.items() if name != "merge_receipt"]
            used.extend(item.id for item in feedback.values())
            change(
                conn,
                t.attempt,
                attempt,
                input_artifact_ids=used,
                **({"cli": selected_cli} if attempt.cli is None and selected_cli is not None else {}),
            )
            if run.stage_id in registry.workflows[request.workflow].planning:
                version += 1
            simulated_snapshot_id = f"{request.id}-simulated"
            stage_input = StageInput(
                project_id=project_id,
                request_id=request.id,
                request_key=request.key,
                title=request.title,
                description=request.description,
                workflow=request.workflow,
                design_choice=request.design_choice,
                design_scope=request.design_scope,
                intake_facts=request.intake_facts,
                touches_ui=request.touches_ui,
                touches_backend=request.touches_backend,
                stage_id=run.stage_id,
                task_key=task_key,
                run_id=run_id,
                attempt_id=lease.attempt_id,
                generation=lease.generation,
                policy_epoch=lease.policy_epoch,
                cli=selected_cli,
                route=(
                    PinnedRoute(
                        cli=selected_cli,
                        model=attempt.model,
                        effort=effort_for_attempt(conn, project_id, attempt.id),
                        account_id=attempt.account_id,
                        account_epoch=attempt.account_epoch,
                        reason=attempt.route_reason,
                        rule_version=attempt.route_rule_version,
                    )
                    if attempt.route_reason is not None
                    and selected_cli in ("claude", "codex")
                    and attempt.model is not None
                    and attempt.account_id is not None
                    and attempt.account_epoch is not None
                    and attempt.route_rule_version is not None
                    else None
                ),
                plan_version=max(1, version),
                base_sha=request.base_sha,
                carried_bases=allowed_plan_bases,
                head_sha=request.head_sha,
                snapshot_id=simulated_snapshot_id,
                artifacts=artifacts,
                feedback=feedback,
                owner_feedback=owner_feedback,
                manager_note=manager_note,
                fresh_environment=manager_case is not None and manager_case.action == "prepare_environment",
                last_error=last_error,
                previous_plan=previous_plan,
            )
        choose_executor = getattr(adapter, "executor", None)
        executor = choose_executor(stage_input) if callable(choose_executor) else "unknown"
        with engine.begin() as conn:
            if fence(conn, lease) is None:
                raise LeaseLost("lease_lost")
            attempt = conn.execute(
                select(t.attempt).where(
                    t.attempt.c.project_id == project_id, t.attempt.c.id == lease.attempt_id
                )
            ).one()
            change(conn, t.attempt, attempt, executor=executor)
        with TemporaryDirectory(prefix="aegisflow-stage-") as directory:
            output_dir = Path(directory)
            deadline = monotonic() + stage.budget.max_minutes * 60 if stage.budget else None
            try:
                result = adapter.run(stage_input, output_dir, stopped)
            finally:
                timeout_reached = timed_out()
                deadline = None
            try:
                record_refusal(engine, lease, result.refusal)
            except SQLAlchemyError:
                # Giữ lease cho recovery phát lại spool; không chốt thành crash.
                return "recovery_required"
            _settle(engine, lease, result, stage, task_id, budget)
            settled = True
            assert result is not None

            def artifact_scope(kind: str, head_sha: str | None) -> ArtifactScope:
                return ArtifactScope(
                    output_dir=output_dir,
                    project_id=project_id,
                    request_id=request.id,
                    stage_run_id=run_id,
                    attempt_id=lease.attempt_id,
                    task_id=run.task_id,
                    kind=kind,
                    base_sha=request.base_sha,
                    head_sha=head_sha,
                    snapshot_id=simulated_snapshot_id,
                )

            _forget_cli(
                engine,
                lease,
                result,
                preserve=any(
                    item.name in ("system_design", "system_design_review") for item in stage.all_outputs
                ),
            )
            if result.unfinished is not None:
                unfinished = prepare_unfinished(
                    store, artifact_scope(UNFINISHED_DIFF, None), result.unfinished
                )
            if timed_out():
                raise TimeoutError()
            if stopped():
                raise InterruptedError()
            if result.error_kind is not None:
                with engine.begin() as conn:
                    fail_attempt(
                        conn,
                        lease,
                        result.error_kind,
                        registry=registry,
                        policy=policy,
                        unfinished=unfinished,
                        block_reason=result.block_reason,
                        cause=result.cause
                        if stage.kind == "llm"
                        or (
                            request.workflow == "scaffold-design"
                            and run.stage_id == "scaffold_plan"
                            and result.block_reason == "template_design_unsupported"
                        )
                        else None,
                    )
                return "failed"
            scope = artifact_scope(
                next(iter(accepted_outputs(registry.stages[run.stage_id], request.workflow))),
                result.head_sha or request.head_sha,
            )
            prepared = prepare_outputs(
                store,
                scope,
                registry.stages[run.stage_id],
                request.workflow,
                output_dir,
                request.design_choice,
            )
            from aegisflow.execution.current_state import check_outputs as check_current_state

            prepared = check_current_state(
                engine,
                store,
                stage_input,
                prepared,
                getattr(getattr(adapter, "settings", None), "data_dir", store.root),
            )
            prepared = check_outputs(
                engine,
                store,
                stage_input,
                prepared,
                getattr(getattr(adapter, "settings", None), "data_dir", store.root),
            )
            failure = verdict({p.ref.kind: p.content for p in prepared})
            if failure is not None and "evidence" not in accepted_outputs(stage, request.workflow):
                with engine.begin() as conn:
                    fail_attempt(
                        conn,
                        lease,
                        failure,
                        reports=prepared,
                        registry=registry,
                        policy=policy,
                        head_sha=result.head_sha,
                    )
                return "failed"
            if "evidence" in accepted_outputs(registry.stages[run.stage_id], request.workflow):
                with engine.connect() as conn:
                    prepared += (seal_evidence(conn, store, scope, request, prepared),)
            repository = None
            if any(item.ref.kind == "lessons" for item in prepared):
                repository = lessons.read_repository(
                    engine,
                    store.root,
                    project_id,
                    request.id,
                    skills=frozenset(skill.id for skill in context_config.skills)
                    if context_config
                    else frozenset(),
                    registry_roles={
                        key: value.role for key, value in registry.stages.items() if value.kind == "llm"
                    },
                )
            if stopped():
                raise InterruptedError()
            with engine.begin() as conn:
                accept(
                    conn,
                    lease,
                    prepared,
                    registry=registry,
                    head_sha=result.head_sha,
                    policy=policy,
                    repository=repository,
                    data_dir=getattr(getattr(adapter, "settings", None), "data_dir", store.root),
                    library=getattr(getattr(adapter, "library", None), "content", None),
                )
            return "accepted"
    except LeaseLost:
        lost.set()
    except Exception as error:
        log.warning("stage_execution_failed stage=%s type=%s", stage_id, type(error).__name__)
        if stage_id == "system_design_review":
            log.exception("system_design_review_stage_failed")
        if not settled:
            _mark_unknown(engine, lease)
            settled = True
        if timed_out() or not stopped():
            if isinstance(error, ArtifactError):
                log.exception("stage_output_failed stage=%s code=%s", stage_id, error.code)
            kind = (
                ErrorKind.TIMEOUT
                if timed_out()
                else evidence_error(error.reasons)
                if isinstance(error, EvidenceRefused)
                else ErrorKind.ENVIRONMENT_MISSING
                if isinstance(error, ArtifactError) and error.code == "repository_base_unreadable"
                else ErrorKind.ARTIFACT_INVALID
                if isinstance(error, ArtifactError)
                else ErrorKind.CRASH
            )
            try:
                with engine.begin() as conn:
                    fail_attempt(
                        conn,
                        lease,
                        kind,
                        block_reason="repository_base_unreadable"
                        if isinstance(error, ArtifactError) and error.code == "repository_base_unreadable"
                        else None,
                        registry=registry,
                        policy=policy,
                        reasons=error.reasons if isinstance(error, EvidenceRefused) else (),
                        cause=(
                            LastError(code="timeout")
                            if timed_out()
                            else LastError(
                                items=error.paths
                                if isinstance(error, PackageRejected)
                                else (error.code.partition(":")[2],)
                                if re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", error.code.partition(":")[2])
                                and mask_secrets(error.code.encode()) == error.code.encode()
                                else (),
                                code=error.code.partition(":")[0]
                                if re.fullmatch(r"[a-z][a-z_]{0,63}", error.code.partition(":")[0])
                                and mask_secrets(error.code.encode()) == error.code.encode()
                                else "artifact_invalid",
                            )
                            if isinstance(error, ArtifactError) and not isinstance(error, EvidenceRefused)
                            else None
                        )
                        if stage is not None and stage.kind == "llm"
                        else None,
                        reports=prepared
                        if isinstance(error, EvidenceRefused)
                        and kind == ErrorKind.REVIEW_CHANGES
                        and not any(reason.code == "review_invalid" for reason in error.reasons)
                        else (),
                        unfinished=unfinished,
                    )
                return "failed"
            except LeaseLost:
                lost.set()
    finally:
        done.set()
        thread.join()
        if not settled:
            _mark_unknown(engine, lease)
    if lost.is_set():
        with engine.begin() as conn:
            reject_output(conn, lease, "lease_lost")
        return "rejected"
    try:
        with engine.begin() as conn:
            fail_attempt(conn, lease, ErrorKind.CRASH, registry=registry, policy=policy)
        return "stopped"
    except LeaseLost:
        with engine.begin() as conn:
            reject_output(conn, lease, "lease_lost")
        return "rejected"
