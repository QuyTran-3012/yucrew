"""Chuẩn bị ngoài khóa; chốt kết quả và phát bước kế trong giao dịch của bên gọi."""

import logging
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal
from uuid import uuid4

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import Connection, Row, exists, func, insert, select, update
from sqlalchemy.exc import SQLAlchemyError

from aegisflow.api.artifacts import ArtifactScope, PreparedArtifact, insert_prepared, prepare, verify_prepared
from aegisflow.api.blobs import BlobStore
from aegisflow.api.decisions import change, request_steps
from aegisflow.context.projection import mask_secrets
from aegisflow.contracts.artifacts import (
    ARTIFACT_KINDS,
    UNFINISHED_DIFF,
    Acceptance,
    ArtifactError,
    BrowserQa,
    ContextPack,
    DesignReview,
    Evidence,
    IntakeFacts,
    Plan,
    Review,
    Security,
    SystemDesign,
    SystemRecord,
    Verify,
    validate_decision_file,
    validate_design_review,
    validate_plan,
    validate_system_design,
)
from aegisflow.contracts.base import Contract, GitSha, canonical_json, digest_of
from aegisflow.contracts.entities import ErrorKind
from aegisflow.contracts.library import LibraryReleaseContent
from aegisflow.db import tables as t
from aegisflow.delivery.carried_base import carried_bases
from aegisflow.design.retest import plan_retest
from aegisflow.events import append_event, enqueue
from aegisflow.execution.adapter import LastError
from aegisflow.knowledge import lessons
from aegisflow.manager.cases import open_case
from aegisflow.orchestration.attempts import (
    Grant,
    Refused,
    authorize_extra_attempt,
    cause_for,
    unconfirmed_runtime,
    use_grant,
)
from aegisflow.orchestration.claim import Lease, _time, fence
from aegisflow.orchestration.design_scope import pinned_has_code
from aegisflow.orchestration.outputs import accepted_outputs, adapter_outputs, file_name, verdict
from aegisflow.orchestration.policy import EnginePolicy
from aegisflow.orchestration.quota_outcome import stored_error
from aegisflow.orchestration.quota_wait import settle_answer, settle_refusal
from aegisflow.orchestration.registry import Registry, StageDef, decide_scope, has_system_design
from aegisflow.orchestration.repair import design_review_repair_used
from aegisflow.orchestration.schedule import (
    after_merge,
    block_request,
    close_request_work,
    first_final,
    plan_after_design_review,
    schedule_next,
)
from aegisflow.orchestration.transitions import State, advance
from aegisflow.orchestration.verify_owner import verify_owner
from aegisflow.quality.artifact_rows import latest_artifacts, verify_record
from aegisflow.quality.seal import Reason, SealInput, decide, to_evidence_criteria

log = logging.getLogger(__name__)

# Bước giao báo mã này khi nhánh đích đổi trước lần đẩy; mọi `stale_revision` khác vẫn chặn.
# Khác `base_moved` của bước dựng plan scaffold, vốn phải chặn.
BASE_MOVED = "base_moved_before_push"


class EvidenceRefused(ArtifactError):
    """Chỉ giữ mã và định danh mục bị từ chối."""

    def __init__(self, reasons: tuple[Reason, ...]) -> None:
        super().__init__("evidence_refused")
        self.reasons = reasons


class LeaseLost(ValueError):
    """Output không còn quyền ghi; bên gọi rollback trước khi ghi rejection."""


class CommitReceipt(Contract):
    run_id: str
    attempt_id: str
    checkpoint_id: str
    next_run_ids: tuple[str, ...]
    replayed: bool = False


class Checkpoint(SystemRecord):
    receipt: CommitReceipt


class FailureOutcome(Contract):
    action: Literal["retry", "route", "failed", "blocked"]
    reason: str | None = None
    next_run_ids: tuple[str, ...] = ()


def prepare_outputs(
    store: BlobStore,
    scope: ArtifactScope,
    stage: StageDef,
    workflow: str,
    output_dir: Path,
    design_choice: str | None = None,
) -> tuple[PreparedArtifact, ...]:
    names = adapter_outputs(stage, workflow, design_choice)
    files = {file_name(name): name for name in names}
    try:
        actual = {path.name for path in output_dir.iterdir()}
        if actual != set(files):
            log.warning(
                "stage_output_files_mismatch stage=%s expected=%s actual=%s",
                stage.label,
                sorted(files),
                sorted(actual),
            )
            raise ArtifactError("artifact_invalid")
        return tuple(
            prepare(
                store, scope.model_copy(update={"kind": kind, "output_dir": output_dir}), Path(file), "worker"
            )
            for file, kind in sorted(files.items())
        )
    except ArtifactError as error:
        log.warning("stage_output_artifact_invalid stage=%s code=%s", stage.label, error.code)
        raise ArtifactError("artifact_invalid") from None
    except OSError:
        raise ArtifactError("artifact_invalid") from None


def prepare_unfinished(store: BlobStore, scope: ArtifactScope, patch: bytes) -> PreparedArtifact | None:
    """Diff dở chỉ để đọc lại: không chuẩn bị được thì bỏ, lượt vẫn kết thúc như cũ."""
    try:
        with TemporaryDirectory(prefix="aegisflow-unfinished-") as directory:
            root = Path(directory)
            (root / UNFINISHED_DIFF).write_bytes(patch)
            return prepare(
                store,
                scope.model_copy(update={"output_dir": root}),
                Path(UNFINISHED_DIFF),
                "worker",
            )
    except (ArtifactError, OSError) as error:
        log.warning("unfinished_diff_dropped %s", getattr(error, "code", type(error).__name__))
        return None


def _event(lease: Lease, at: datetime, **extra: str) -> dict[str, str]:
    return {
        "actor": "worker",
        "at": at.isoformat(),
        "requestId": lease.request_id,
        "runId": lease.run_id,
        "attemptId": lease.attempt_id,
    } | extra


def _row(conn: Connection, table, lease: Lease, id_: str | None = None):
    return conn.execute(
        select(table).where(table.c.project_id == lease.project_id, table.c.id == (id_ or lease.request_id))
    ).one()


def _lock_request(conn: Connection, lease: Lease):
    row = conn.execute(
        select(t.request)
        .where(t.request.c.project_id == lease.project_id, t.request.c.id == lease.request_id)
        .with_for_update()
    ).first()
    if row is None:
        raise LeaseLost("lease_lost")
    return row


def _lock_work(conn: Connection, lease: Lease) -> None:
    # Khóa trước toàn bộ tập có thể sửa để schedule/cancel không đảo thứ tự khóa.
    for table in (t.task, t.stage_run, t.attempt):
        conn.execute(
            select(table.c.id)
            .where(table.c.project_id == lease.project_id, table.c.request_id == lease.request_id)
            .order_by(table.c.id)
            .with_for_update()
        ).all()


def _replay(conn: Connection, lease: Lease) -> CommitReceipt | None:
    payload = conn.scalar(
        select(t.system_record.c.payload)
        .join(
            t.attempt,
            (t.attempt.c.project_id == t.system_record.c.project_id)
            & (t.attempt.c.checkpoint_id == t.system_record.c.id),
        )
        .where(
            t.attempt.c.project_id == lease.project_id,
            t.attempt.c.request_id == lease.request_id,
            t.attempt.c.stage_run_id == lease.run_id,
            t.attempt.c.id == lease.attempt_id,
        )
    )
    if payload is None:
        return None
    return Checkpoint.model_validate(payload).receipt.model_copy(update={"replayed": True})


def _move(conn: Connection, table, row: Row, command: str, **values) -> None:
    transition = advance(
        State(entity=table.name, status=row.status, revision=row.revision), command, row.revision
    )
    change(conn, table, row, status=transition.status, **values)


def _latest_plan(conn: Connection, request: Row):
    return conn.execute(
        select(t.plan)
        .where(t.plan.c.project_id == request.project_id, t.plan.c.request_id == request.id)
        .order_by(t.plan.c.version.desc())
        .limit(1)
    ).first()


def _acceptance(conn: Connection, request: Row) -> Acceptance:
    content = conn.scalar(
        select(t.artifact.c.content)
        .where(
            t.artifact.c.project_id == request.project_id,
            t.artifact.c.request_id == request.id,
            t.artifact.c.kind == "acceptance",
            ~exists().where(
                t.stage_run.c.project_id == t.artifact.c.project_id,
                t.stage_run.c.id == t.artifact.c.stage_run_id,
                (t.stage_run.c.status == "failed") | (t.stage_run.c.reason == "superseded"),
            ),
        )
        .order_by(t.artifact.c.created_at.desc(), t.artifact.c.revision.desc(), t.artifact.c.id.desc())
        .limit(1)
    )
    if content is None:
        raise ArtifactError("artifact_invalid")
    return Acceptance.model_validate(content)


def _task_checkpoints(conn: Connection, request: Row) -> tuple[str, ...]:
    rows = conn.execute(
        select(t.stage_run.c.task_id, t.attempt.c.checkpoint_id)
        .join(
            t.attempt,
            (t.attempt.c.project_id == t.stage_run.c.project_id)
            & (t.attempt.c.stage_run_id == t.stage_run.c.id),
        )
        .join(
            t.task, (t.task.c.project_id == t.stage_run.c.project_id) & (t.task.c.id == t.stage_run.c.task_id)
        )
        .where(
            t.stage_run.c.project_id == request.project_id,
            t.stage_run.c.request_id == request.id,
            t.stage_run.c.task_id.is_not(None),
            t.task.c.status != "cancelled",
            t.stage_run.c.status == "succeeded",
            t.stage_run.c.reason.is_distinct_from("superseded"),
            t.attempt.c.checkpoint_id.is_not(None),
        )
        .order_by(t.stage_run.c.step_index, t.stage_run.c.run_no, t.attempt.c.generation)
    )
    latest = {row.task_id: row.checkpoint_id for row in rows}
    return tuple(latest[key] for key in sorted(latest))


def seal_evidence(
    conn: Connection,
    store: BlobStore,
    scope: ArtifactScope,
    request_row: Row,
    prepared: tuple[PreparedArtifact, ...],
) -> PreparedArtifact:
    """Dựng evidence từ snapshot đọc, không lấy khóa hàng; accept kiểm lại snapshot."""
    evidence = _evidence(conn, request_row, prepared)
    with TemporaryDirectory(prefix="aegisflow-evidence-") as directory:
        root = Path(directory)
        (root / "evidence.json").write_bytes(canonical_json(evidence.model_dump(mode="json")))
        return prepare(
            store,
            scope.model_copy(update={"kind": "evidence", "output_dir": root}),
            Path("evidence.json"),
            "worker",
        )


def _evidence(conn: Connection, request_row: Row, prepared: tuple[PreparedArtifact, ...]) -> Evidence:
    plan_row = _latest_plan(conn, request_row)
    review = next((item for item in prepared if item.ref.kind == "review"), None)
    if plan_row is None or review is None:
        raise ArtifactError("artifact_invalid")
    review_head = review.ref.head_sha
    if review_head is None:
        raise EvidenceRefused((Reason(code="stale_head", items=("review",)),))
    plan = Plan.model_validate(plan_row.payload)
    latest, tasks = latest_artifacts(conn, request_row, plan)
    if "security" not in latest or request_row.touches_ui and "browser_qa" not in latest:
        raise ArtifactError("artifact_invalid")
    acceptance = _acceptance(conn, request_row)
    if "verify" not in latest:
        raise EvidenceRefused(
            (
                Reason(code="verify_failed", items=()),
                Reason(code="criteria_missing", items=tuple(c.id for c in acceptance.criteria if c.required)),
            )
        )
    verify = latest["verify"]
    verified = verify_record(verify, request_row.head_sha)
    decision = decide(
        SealInput(
            plan=plan,
            plan_digest=plan_row.digest,
            acceptance=acceptance,
            base_sha=request_row.base_sha,
            plan_bases=carried_bases(conn, request_row.project_id, request_row.id),
            head_sha=request_row.head_sha,
            verify=verified,
            task_verifies=tasks,
            base_verify=None,
            receipts=(),
            security=Security.model_validate(latest["security"].content),
            security_head_sha=latest["security"].head_sha,
            review=Review.model_validate(review.content),
            review_head_sha=review_head,
        )
    )
    if not decision.allowed:
        raise EvidenceRefused(decision.reasons)
    evidence = Evidence(
        base_sha=request_row.base_sha,
        head_sha=request_row.head_sha,
        plan_digest=plan_row.digest,
        design_digest=latest["design_check"].sha256 if "design_check" in latest else None,
        config_digest=plan.config_digest,
        task_checkpoints=_task_checkpoints(conn, request_row),
        criteria=to_evidence_criteria(decision),
        verify_id=verify.id,
        security_id=latest["security"].id,
        browser_qa_id=latest["browser_qa"].id if request_row.touches_ui else None,
        review_id=review.ref.id,
        digest="0" * 64,
    )
    return evidence.model_copy(update={"digest": digest_of(evidence, {"digest"})})


def _validate(
    conn: Connection,
    request: Row,
    run: Row,
    lease: Lease,
    outputs: tuple[PreparedArtifact, ...],
    registry: Registry,
    head_sha: str | None,
    *,
    failure: bool = False,
    library: LibraryReleaseContent | None = None,
) -> None:
    if head_sha is not None:
        try:
            TypeAdapter(GitSha).validate_python(head_sha)
        except ValidationError:
            raise ArtifactError("artifact_invalid") from None
    if len({p.ref.kind for p in outputs}) != len(outputs) or {p.ref.kind for p in outputs} != (
        adapter_outputs(registry.stages[run.stage_id], request.workflow, request.design_choice)
        if failure
        else accepted_outputs(registry.stages[run.stage_id], request.workflow, request.design_choice)
    ):
        raise ArtifactError("artifact_invalid")
    for item in outputs:
        verify_prepared(item)
        ref = item.ref
        if (ref.project_id, ref.request_id, ref.stage_run_id, ref.attempt_id, ref.task_id) != (
            lease.project_id,
            lease.request_id,
            lease.run_id,
            lease.attempt_id,
            run.task_id,
        ) or ref.base_sha != request.base_sha:
            raise ArtifactError("artifact_invalid")
        if ref.kind == "diff" and not failure:
            from aegisflow.execution.current_state import Ceiling
            from aegisflow.execution.current_state import check_digest as current_state_digest

            if request.current_state_ceiling is not None:
                ceiling = Ceiling.model_validate(request.current_state_ceiling)
                if (
                    request.base_sha != ceiling.base_sha
                    or item.current_state_check_digest != current_state_digest(ceiling, item)
                ):
                    raise ArtifactError("current_state_unchecked")
            from aegisflow.execution.packages import check_digest, enforced

            payload = conn.scalar(
                select(t.plan.c.payload).where(
                    t.plan.c.project_id == lease.project_id,
                    t.plan.c.request_id == lease.request_id,
                    t.plan.c.version == run.plan_version,
                )
            )
            if isinstance(payload, dict) and (
                payload.get("package_policy") is not None or payload.get("outside_library")
            ):
                approved = Plan.model_validate(payload)
                if enforced(approved) and item.package_check_digest != check_digest(approved, item):
                    raise ArtifactError("package_undeclared")
        if ref.kind in ("plan", "evidence", "tokens"):
            model = ARTIFACT_KINDS[ref.kind].model_validate(item.content)
            if (item.content or {}).get("digest") != digest_of(model, {"digest"}):
                raise ArtifactError("digest_mismatch")
        if ref.kind == "system_design":
            design = SystemDesign.model_validate(item.content)
            if request.design_scope not in ("delta", "full") or design.scope != request.design_scope:
                raise ArtifactError("design_scope_mismatch")
            designer = conn.scalar(
                select(t.attempt.c.cli).where(
                    t.attempt.c.project_id == lease.project_id, t.attempt.c.id == lease.attempt_id
                )
            )
            if designer is None or design.designer != designer:
                raise ArtifactError("design_designer_mismatch")
            context_content = conn.scalar(
                select(t.artifact.c.content)
                .join(
                    t.stage_run,
                    (t.stage_run.c.project_id == t.artifact.c.project_id)
                    & (t.stage_run.c.id == t.artifact.c.stage_run_id),
                )
                .where(
                    t.artifact.c.project_id == request.project_id,
                    t.artifact.c.request_id == request.id,
                    t.artifact.c.kind == "context_pack",
                    t.stage_run.c.status == "succeeded",
                    t.stage_run.c.reason.is_distinct_from("superseded"),
                )
                .order_by(
                    t.artifact.c.created_at.desc(), t.artifact.c.revision.desc(), t.artifact.c.id.desc()
                )
                .limit(1)
            )
            pack = ContextPack.model_validate(context_content) if context_content is not None else None
            if pack is None:
                raise ArtifactError("design_facts_missing")
            library_supports = {
                item.metadata.id: item.metadata.supports
                for item in (library.stacks if library is not None else ())
            }
            current_stack = {item.name: item.version for item in pack.stack.framework} | {
                name: "present"
                for name in (*pack.stack.lang, *pack.stack.ui, *pack.stack.db, *pack.stack.test)
            }
            validate_system_design(
                design,
                scope=request.design_scope,
                library=library_supports,
                current_stack=current_stack,
                commit_files=pack.tree,
            )
        if ref.kind == "system_design_review":
            review = DesignReview.model_validate(item.content)
            design_content = conn.scalar(
                select(t.artifact.c.content)
                .join(
                    t.stage_run,
                    (t.stage_run.c.project_id == t.artifact.c.project_id)
                    & (t.stage_run.c.id == t.artifact.c.stage_run_id),
                )
                .where(
                    t.artifact.c.project_id == request.project_id,
                    t.artifact.c.request_id == request.id,
                    t.artifact.c.kind == "system_design",
                    t.stage_run.c.status == "succeeded",
                    t.stage_run.c.reason.is_distinct_from("superseded"),
                )
                .order_by(
                    t.artifact.c.created_at.desc(), t.artifact.c.revision.desc(), t.artifact.c.id.desc()
                )
                .limit(1)
            )
            if design_content is None:
                raise ArtifactError("review_design_missing")
            design = SystemDesign.model_validate(design_content)
            validate_design_review(review, design)
            reviewer_attempt = conn.execute(
                select(t.attempt.c.cli, t.attempt.c.account_id).where(
                    t.attempt.c.project_id == lease.project_id,
                    t.attempt.c.id == lease.attempt_id,
                )
            ).one()
            reviewer = reviewer_attempt.cli
            if reviewer is None and reviewer_attempt.account_id is not None:
                provider = conn.scalar(
                    select(t.runtime_account.c.provider).where(
                        t.runtime_account.c.id == reviewer_attempt.account_id
                    )
                )
                reviewer = "claude" if provider == "anthropic" else "codex" if provider == "openai" else None
            if reviewer is None or review.same_cli != (reviewer == design.designer):
                raise ArtifactError("review_same_cli_mismatch")
        if ref.kind == "plan":
            plan = Plan.model_validate(item.content)
            latest = _latest_plan(conn, request)
            if plan.version != (latest.version + 1 if latest else 1):
                raise ArtifactError("stale_revision")
            if plan.workflow != request.workflow or plan.base_sha != request.base_sha:
                raise ArtifactError("stale_revision")
            acceptance = next(
                (Acceptance.model_validate(p.content) for p in outputs if p.ref.kind == "acceptance"), None
            )
            design_content = conn.scalar(
                select(t.artifact.c.content)
                .join(
                    t.stage_run,
                    (t.stage_run.c.project_id == t.artifact.c.project_id)
                    & (t.stage_run.c.id == t.artifact.c.stage_run_id),
                )
                .where(
                    t.artifact.c.project_id == request.project_id,
                    t.artifact.c.request_id == request.id,
                    t.artifact.c.kind == "system_design",
                    t.stage_run.c.status == "succeeded",
                    t.stage_run.c.reason.is_distinct_from("superseded"),
                )
                .order_by(
                    t.artifact.c.created_at.desc(), t.artifact.c.revision.desc(), t.artifact.c.id.desc()
                )
                .limit(1)
            )
            design = SystemDesign.model_validate(design_content) if design_content is not None else None
            if (
                request.design_choice is not None
                and request.design_scope in ("delta", "full")
                and design is None
            ):
                raise ArtifactError("plan_design_missing")
            validate_plan(plan, acceptance or _acceptance(conn, request), design)
            if design is not None and design.decisions:
                context = conn.scalar(
                    select(t.artifact.c.content)
                    .join(
                        t.stage_run,
                        (t.stage_run.c.project_id == t.artifact.c.project_id)
                        & (t.stage_run.c.id == t.artifact.c.stage_run_id),
                    )
                    .where(
                        t.artifact.c.project_id == request.project_id,
                        t.artifact.c.request_id == request.id,
                        t.artifact.c.kind == "context_pack",
                        t.stage_run.c.status == "succeeded",
                        t.stage_run.c.reason.is_distinct_from("superseded"),
                    )
                    .order_by(
                        t.artifact.c.created_at.desc(), t.artifact.c.revision.desc(), t.artifact.c.id.desc()
                    )
                    .limit(1)
                )
                if context is None:
                    raise ArtifactError("design_facts_missing")
                validate_decision_file(plan, design, ContextPack.model_validate(context).tree)
        if ref.kind == "evidence":
            evidence = Evidence.model_validate(item.content)
            try:
                current = _evidence(conn, request, outputs)
            except EvidenceRefused:
                raise ArtifactError("stale_revision") from None
            if (
                ref.head_sha != request.head_sha
                or head_sha is not None
                and head_sha != request.head_sha
                or evidence != current
            ):
                raise ArtifactError("stale_revision")
        elif ref.head_sha is not None and ref.head_sha != (head_sha or request.head_sha):
            raise ArtifactError("stale_revision")


def _save_plan(
    conn: Connection, request: Row, outputs: tuple[PreparedArtifact, ...], registry: Registry
) -> None:
    for item in outputs:
        if item.ref.kind != "plan":
            continue
        value = Plan.model_validate(item.content)
        conn.execute(
            insert(t.plan).values(
                project_id=request.project_id,
                request_id=request.id,
                version=value.version,
                digest=value.digest,
                artifact_id=item.ref.id,
                payload=value.model_dump(mode="json"),
            )
        )
        from aegisflow.manager.question import close_questions

        close_questions(
            conn, request.project_id, request.id, "owner_plan", conn.scalar(select(func.clock_timestamp()))
        )
        existing = {
            row.key: row
            for row in conn.execute(
                select(t.task).where(
                    t.task.c.project_id == request.project_id, t.task.c.request_id == request.id
                )
            )
        }
        keys = {task.key for task in value.tasks}
        for row in existing.values():
            if row.key not in keys and row.status != "cancelled":
                _move(conn, t.task, row, "supersede" if row.status == "completed" else "cancel")
        for task in value.tasks:
            if task.key in existing:
                row = existing[task.key]
                if row.status != "planned":
                    _move(conn, t.task, row, "replan", title=task.title)
                else:
                    change(conn, t.task, row, title=task.title)
            else:
                conn.execute(
                    insert(t.task).values(
                        project_id=request.project_id,
                        request_id=request.id,
                        id=uuid4().hex,
                        key=task.key,
                        title=task.title,
                        status="planned",
                        revision=1,
                        token_estimate=sum(
                            budget.max_tokens
                            for name in registry.workflows[request.workflow].per_task
                            if (budget := registry.stages[name].budget) is not None
                            and budget.max_tokens is not None
                        ),
                    )
                )


def _checkpoint(conn: Connection, lease: Lease, receipt: CommitReceipt) -> None:
    record = Checkpoint(
        kind="checkpoint",
        record_id=receipt.checkpoint_id,
        project_id=lease.project_id,
        request_id=lease.request_id,
        stage_run_id=lease.run_id,
        revision=1,
        digest=digest_of(receipt),
        producer="worker",
        actor_id="worker",
        authorized_actor_id="worker",
        gate_run_id=None,
        active=True,
        receipt=receipt,
    )
    conn.execute(
        insert(t.system_record).values(
            project_id=lease.project_id,
            id=record.record_id,
            request_id=lease.request_id,
            kind=record.kind,
            producer=record.producer,
            payload=record.model_dump(mode="json"),
        )
    )


def accept(
    conn: Connection,
    lease: Lease,
    outputs: tuple[PreparedArtifact, ...],
    *,
    registry: Registry,
    head_sha: str | None = None,
    supported: frozenset[str] | None = None,
    policy: EnginePolicy | None = None,
    now: datetime | None = None,
    repository: lessons.Repository | None = None,
    reuse=None,
    data_dir: Path | None = None,
    library: LibraryReleaseContent | None = None,
) -> CommitReceipt:
    request = _lock_request(conn, lease)
    if receipt := _replay(conn, lease):
        return receipt
    _lock_work(conn, lease)
    run = fence(conn, lease, now=now)
    if run is None:
        raise LeaseLost("lease_lost")
    at = _time(conn, now)
    if reuse is not None:
        from aegisflow.execution.reuse import matches

        if not matches(conn, request, run, registry, reuse):
            raise LeaseLost("lease_lost")
    try:
        _validate(conn, request, run, lease, outputs, registry, head_sha, library=library)
    except ArtifactError as error:
        log.warning("stage_commit_validation_failed stage=%s code=%s", run.stage_id, error.code)
        raise
    design_update = {}
    if run.stage_id == "intake" and has_system_design(registry, request.workflow, request.design_choice):
        code_present = pinned_has_code(conn, request, data_dir)
        if code_present is None:
            raise ArtifactError("repository_base_unreadable")
        facts = IntakeFacts.model_validate(
            next(item.content for item in outputs if item.ref.kind == "intake_facts")
        )
        scope = decide_scope(facts, choice=request.design_choice, has_code=code_present)
        design_update = {
            "intake_facts": facts.model_dump(mode="json"),
            "design_scope": scope,
            "design_review_state": "pending"
            if scope == "full" or (scope == "delta" and facts.large)
            else None,
            "design_review_repaired_digest": None,
        }
    if verdict({p.ref.kind: p.content for p in outputs}):
        raise ArtifactError("artifact_invalid")
    for item in outputs:
        insert_prepared(conn, item)
    _save_plan(conn, request, outputs, registry)
    attempt = _row(conn, t.attempt, lease, lease.attempt_id)
    advance(State(entity="attempt", status="active", revision=attempt.revision), "end", attempt.revision)
    change(
        conn,
        t.attempt,
        attempt,
        ended_at=at,
        outcome="passed",
        holds_write=False,
        output_artifact_ids=[p.ref.id for p in outputs],
    )
    settle_answer(conn, lease, attempt, at=at)
    _move(conn, t.stage_run, run, "succeed")
    resolved = conn.execute(
        update(t.manager_case)
        .where(
            t.manager_case.c.project_id == lease.project_id,
            t.manager_case.c.request_id == lease.request_id,
            t.manager_case.c.stage_id == run.stage_id,
            t.manager_case.c.task_id.is_not_distinct_from(run.task_id),
            t.manager_case.c.outcome == "pending",
        )
        .values(outcome="resolved")
        .returning(t.manager_case.c.id, t.manager_case.c.action)
    ).all()
    steps = request_steps(conn, registry, request)
    if run.task_id is not None and not any(
        s.task_key == steps[run.step_index].task_key and not s.skipped for s in steps[run.step_index + 1 :]
    ):
        _move(conn, t.task, _row(conn, t.task, lease, run.task_id), "complete")
    design_review = next(
        (
            DesignReview.model_validate(item.content)
            for item in outputs
            if item.ref.kind == "system_design_review"
        ),
        None,
    )
    review_repair = (
        run.stage_id == "system_design_review"
        and design_review is not None
        and any(item.level == "must_fix" for item in design_review.findings)
        and not design_review_repair_used(request)
    )
    if review_repair:
        assert design_review is not None
        design_step = next(i for i, step in enumerate(steps) if step.stage_id == "system_design")
        _supersede_from(conn, request, design_step)
        design_update.update(
            cursor=design_step,
            current_stage_id=None,
            design_review_state="pending",
            design_review_repaired_digest=design_review.design_digest,
        )
    elif run.stage_id == "system_design_review":
        design_update["design_review_state"] = "reviewed"
    change(
        conn,
        t.request,
        request,
        cursor=(
            request.cursor
            if run.reason == "manager_independent"
            else design_update.get("cursor", run.step_index + 1)
        ),
        current_stage_id=design_update.get("current_stage_id", request.current_stage_id),
        updated_at=at,
        **{key: value for key, value in design_update.items() if key not in ("cursor", "current_stage_id")},
        **({"head_sha": head_sha} if head_sha is not None else {}),
    )
    request = _row(conn, t.request, lease)
    # Cùng giao dịch với kết quả stage, trước mọi event vì bộ đếm event là khóa cuối.
    learned = None
    for item in outputs:
        if item.ref.kind == "lessons" and item.content is not None:
            learned = lessons.record(
                conn, request, item.ref.id, item.content, repository or lessons.Repository()
            )
    next_runs = schedule_next(
        conn,
        request,
        registry=registry,
        now=at,
        supported=supported,
        follow_base=policy.follow_base if policy else False,
    )
    receipt = CommitReceipt(
        run_id=run.id, attempt_id=lease.attempt_id, checkpoint_id=uuid4().hex, next_run_ids=next_runs
    )
    _checkpoint(conn, lease, receipt)
    change(conn, t.attempt, attempt, checkpoint_id=receipt.checkpoint_id)
    append_event(
        conn,
        lease.project_id,
        "stage.succeeded",
        _event(lease, at)
        | ({"reused": True, "reusedAttemptId": reuse.previous_attempt_id} if reuse else {})
        | ({"code": "check_unstable"} if any(row.action == "rerun_check" for row in resolved) else {}),
        actor_id=None,
    )
    if run.stage_id == "system_design_review":
        append_event(
            conn,
            lease.project_id,
            "design.review_state",
            _event(lease, at)
            | {
                "state": "pending" if review_repair else "reviewed",
                "sameCli": design_review.same_cli if design_review else None,
                "findings": len(design_review.findings) if design_review else 0,
                "leftAfterRepair": bool(
                    design_review
                    and not review_repair
                    and any(item.level == "must_fix" for item in design_review.findings)
                ),
            },
            actor_id=None,
        )
    if learned is not None:
        append_event(
            conn,
            lease.project_id,
            "knowledge.lessons_proposed",
            _event(lease, at) | learned,
            actor_id=None,
        )
    return receipt


def reject_output(conn: Connection, lease: Lease, reason: str, now: datetime | None = None) -> None:
    _lock_request(conn, lease)
    if (
        conn.scalar(
            select(t.event.c.stream_seq).where(
                t.event.c.project_id == lease.project_id,
                t.event.c.type == "attempt.output_rejected",
                t.event.c.payload["attemptId"].astext == lease.attempt_id,
            )
        )
        is None
    ):
        append_event(
            conn,
            lease.project_id,
            "attempt.output_rejected",
            _event(lease, _time(conn, now), reason=reason),
            actor_id=None,
        )


def fail_attempt(
    conn: Connection,
    lease: Lease,
    error_kind: ErrorKind,
    *,
    registry: Registry,
    policy: EnginePolicy,
    reports: tuple[PreparedArtifact, ...] = (),
    reasons: tuple[Reason, ...] = (),
    head_sha: str | None = None,
    unfinished: PreparedArtifact | None = None,
    block_reason: str | None = None,
    cause: LastError | None = None,
    now: datetime | None = None,
) -> FailureOutcome:
    """Kết thúc một lượt lỗi: thử lại, quay về bước sửa, dừng hoặc chặn request."""
    outcome = _fail(
        conn,
        lease,
        error_kind,
        registry=registry,
        policy=policy,
        reports=reports,
        head_sha=head_sha,
        unfinished=unfinished,
        block_reason=block_reason,
        cause=cause,
        now=now,
    )
    payload: dict[str, object] = dict(
        _event(lease, _time(conn, now), errorKind=error_kind.value, action=outcome.action)
    )
    if outcome.reason == BASE_MOVED:
        payload["reason"] = outcome.reason
    if error_kind is ErrorKind.ENVIRONMENT_MISSING and block_reason == "no_test_suite":
        payload["detail"] = "no_test_suite"
    if cause is not None:
        payload["cause"] = {
            "code": cause.code
            if mask_secrets(cause.code.encode()) == cause.code.encode()
            else "artifact_invalid",
            "items": [mask_secrets(item.encode()).decode()[:200] for item in cause.items],
        }
    if reasons:
        payload["reasons"] = [
            {"code": reason.code, "items": [item[:200] for item in reason.items[:20]]} for reason in reasons
        ]
    append_event(
        conn,
        lease.project_id,
        "stage.failed",
        payload,
        actor_id=None,
    )
    return outcome


def _fail(
    conn: Connection,
    lease: Lease,
    error_kind: ErrorKind,
    *,
    registry: Registry,
    policy: EnginePolicy,
    reports: tuple[PreparedArtifact, ...],
    head_sha: str | None,
    unfinished: PreparedArtifact | None,
    block_reason: str | None,
    cause: LastError | None,
    now: datetime | None,
) -> FailureOutcome:
    request = _lock_request(conn, lease)
    _lock_work(conn, lease)
    run = fence(conn, lease, now=now)
    if run is None:
        raise LeaseLost("lease_lost")
    at = _time(conn, now)
    if reports:
        _validate(conn, request, run, lease, reports, registry, head_sha, failure=True)
        review = next((Review.model_validate(p.content) for p in reports if p.ref.kind == "review"), None)
        if review is not None:
            keys = {step.task_key for step in request_steps(conn, registry, request)}
            if any(item.task_key not in keys for item in review.must_fix):
                raise ArtifactError("artifact_invalid")
        for item in reports:
            insert_prepared(conn, item)
    if unfinished is not None:
        _keep_unfinished(conn, run, lease, unfinished)
    attempt = _row(conn, t.attempt, lease, lease.attempt_id)
    advance(State(entity="attempt", status="active", revision=attempt.revision), "end", attempt.revision)
    change(
        conn,
        t.attempt,
        attempt,
        ended_at=at,
        outcome="quota" if stored_error(conn, lease) == ErrorKind.QUOTA else "failed",
        holds_write=False,
        error_kind=error_kind,
        output_artifact_ids=[p.ref.id for p in reports],
    )
    return finish_failure(
        conn,
        lease,
        request,
        run,
        error_kind,
        registry=registry,
        policy=policy,
        at=at,
        reports=reports,
        block_reason=block_reason,
        failure_cause=cause,
    )


def _keep_unfinished(conn: Connection, run: Row, lease: Lease, item: PreparedArtifact) -> None:
    """Không ghi vào output_artifact_ids; savepoint để lỗi ghi không cản việc chuyển CLI."""
    ref = item.ref
    if (ref.kind, ref.project_id, ref.request_id, ref.stage_run_id, ref.attempt_id, ref.task_id) != (
        UNFINISHED_DIFF,
        lease.project_id,
        lease.request_id,
        lease.run_id,
        lease.attempt_id,
        run.task_id,
    ):
        log.warning("unfinished_diff_dropped scope_mismatch")
        return
    try:
        with conn.begin_nested():
            insert_prepared(conn, item)
    except (ArtifactError, SQLAlchemyError) as error:
        log.warning("unfinished_diff_dropped %s", type(error).__name__)


def _retry_run(
    conn: Connection, lease: Lease, request: Row, run: Row, grant: Grant, not_before: datetime | None
) -> None:
    _move(conn, t.stage_run, run, "requeue", not_before=not_before)
    use_grant(conn, grant, run.id)
    enqueue(
        conn,
        lease.project_id,
        "stage.ready",
        f"stage.ready:{run.id}:{lease.generation + 1}",
        {"run_id": run.id, "request_id": request.id, "generation": lease.generation + 1},
    )


def _repair_tasks(conn: Connection, request: Row, reports: tuple[PreparedArtifact, ...]) -> set[str] | None:
    review = next((Review.model_validate(p.content) for p in reports if p.ref.kind == "review"), None)
    if review is not None and review.must_fix:
        return {item.task_key for item in review.must_fix}
    qa = next((BrowserQa.model_validate(p.content) for p in reports if p.ref.kind == "browser_qa"), None)
    if qa is None:
        return None
    row = _latest_plan(conn, request)
    if row is None:
        raise ArtifactError("artifact_invalid")
    result = plan_retest(qa, Plan.model_validate(row.payload))
    return {key for key, failures in result.task_keys.items() if failures}


def _supersede_from(conn: Connection, request: Row, start: int) -> None:
    """Giữ lịch sử và receipt, nhưng mọi output từ bước này đã hết hiệu lực."""
    rows = conn.execute(
        select(t.stage_run).where(
            t.stage_run.c.project_id == request.project_id,
            t.stage_run.c.request_id == request.id,
            t.stage_run.c.step_index >= start,
            t.stage_run.c.status != "skipped",
        )
    ).all()
    for row in rows:
        change(conn, t.stage_run, row, reason="superseded")


def _follow_moved_base(
    conn: Connection, lease: Lease, request: Row, run: Row, *, registry: Registry, at: datetime
) -> FailureOutcome | None:
    """Đưa request về đầu các bước kiểm cuối để chờ theo base mới. Agent không sai nên không tính lượt thử."""
    if request.status not in ("running", "paused"):
        return None
    final = registry.workflows[request.workflow].final.stages
    first = first_final(request_steps(conn, registry, request), len(final))
    if first is None or run.step_index < first:
        return None
    # Hủy chứ không báo hỏng: thẻ bàn giao đọc lý do dừng từ run hỏng mới nhất.
    _move(conn, t.stage_run, run, "cancel")
    _supersede_from(conn, request, first)
    change(conn, t.request, request, cursor=first, current_stage_id=None, updated_at=at)
    next_runs = schedule_next(
        conn, _row(conn, t.request, lease), registry=registry, now=at, follow_base=True
    )  # đang tạm dừng thì không tạo gì; chạy tiếp sẽ dừng chờ ở đúng bước này
    return FailureOutcome(action="route", reason=BASE_MOVED, next_run_ids=next_runs)


def failure_target(conn, request, run, registry, cause, reports):
    stage = registry.stages[run.stage_id]
    generated = registry.workflows[request.workflow].generated
    route = stage.scope_error if cause == "scope" else None if generated else stage.on_fail
    steps = request_steps(conn, registry, request)
    key = (
        conn.scalar(
            select(t.task.c.key).where(t.task.c.project_id == request.project_id, t.task.c.id == run.task_id)
        )
        if run.task_id
        else None
    )
    target = next(
        (
            i
            for i in reversed(range(run.step_index + 1))
            if route
            and steps[i].stage_id == route.route
            and not steps[i].skipped
            and (key is None or steps[i].task_key == key)
        ),
        None,
    )
    keys = _repair_tasks(conn, request, reports)
    if run.task_id is None and cause == "fix":
        verify = next((Verify.model_validate(p.content) for p in reports if p.ref.kind == "verify"), None)
        if verify is not None:
            plan_row = _latest_plan(conn, request)
            owner = verify_owner(verify, Plan.model_validate(plan_row.payload)) if plan_row else None
            if owner is not None:
                keys = {owner}
    if keys is not None and route is not None:
        target = next(
            (
                i
                for i, step in enumerate(steps[: run.step_index + 1])
                if step.stage_id == route.route and not step.skipped and step.task_key in keys
            ),
            None,
        )
        if target is None and any(p.ref.kind == "review" for p in reports) and keys:
            raise ArtifactError("artifact_invalid")
    target_task = None
    if target is not None and steps[target].task_key is not None:
        target_task = conn.scalar(
            select(t.task.c.id).where(
                t.task.c.project_id == request.project_id,
                t.task.c.request_id == request.id,
                t.task.c.key == steps[target].task_key,
            )
        )
    return steps, target, target_task


def route_failure(conn, request, steps, target, grant, registry, at, *, follow_base, request_values=None):
    _supersede_from(conn, request, target)
    task_keys = {step.task_key for step in steps[target:] if step.task_key is not None}
    tasks = conn.execute(
        select(t.task)
        .where(
            t.task.c.project_id == request.project_id,
            t.task.c.request_id == request.id,
            t.task.c.key.in_(task_keys),
        )
        .order_by(t.task.c.id)
    ).all()
    for task in tasks:
        if task.status in ("completed", "failed", "blocked"):
            _move(conn, t.task, task, "requeue")
    change(conn, t.request, request, cursor=target, **(request_values or {}))
    next_runs = schedule_next(
        conn,
        conn.execute(
            select(t.request).where(
                t.request.c.project_id == request.project_id, t.request.c.id == request.id
            )
        ).one(),
        registry=registry,
        now=at,
        follow_base=follow_base,
    )
    if next_runs:  # đang tạm dừng thì bước kế được tạo khi chạy tiếp
        use_grant(conn, grant, next_runs[0])
    return next_runs


def finish_failure(
    conn: Connection,
    lease: Lease,
    request: Row,
    run: Row,
    error_kind: ErrorKind,
    *,
    registry: Registry,
    policy: EnginePolicy,
    at: datetime,
    reports: tuple[PreparedArtifact, ...] = (),
    block_reason: str | None = None,
    failure_cause: LastError | None = None,
) -> FailureOutcome:
    """Quyết định sau khi lượt đã kết thúc; bên gọi giữ toàn bộ khóa công việc."""
    if run.reason == "manager_independent":
        _move(conn, t.stage_run, run, "fail", reason=error_kind.value)
        if run.task_id is not None:
            _move(conn, t.task, _row(conn, t.task, lease, run.task_id), "fail")
        settle_answer(conn, lease, _row(conn, t.attempt, lease, lease.attempt_id), at=at)
        next_runs = schedule_next(conn, request, registry=registry, now=at)
        return FailureOutcome(action="blocked", reason="manager_question", next_run_ids=next_runs)
    if unconfirmed_runtime(conn, lease.project_id, request.id):
        if after_merge(request):
            _move(conn, t.stage_run, run, "fail", reason="reconciliation_required")
            return FailureOutcome(action="failed", reason="reconciliation_required")
        block_request(conn, request, "reconciliation_required", at)
        return FailureOutcome(action="blocked", reason="reconciliation_required")
    attempt = _row(conn, t.attempt, lease, lease.attempt_id)
    outcome = settle_refusal(conn, lease, request, run, attempt, registry=registry, at=at)
    if outcome is not None:
        return outcome
    settle_answer(conn, lease, attempt, at=at)
    if after_merge(request):
        _move(conn, t.stage_run, run, "fail", reason=error_kind.value)
        return FailureOutcome(action="failed", reason=error_kind.value)
    if block_reason == BASE_MOVED:
        followed = (
            _follow_moved_base(conn, lease, request, run, registry=registry, at=at)
            if policy.follow_base
            else None
        )
        if followed is not None:
            return followed
        block_reason = None
    cause = None if stored_error(conn, lease) is not None else cause_for(error_kind)
    stage = registry.stages[run.stage_id]
    if error_kind is ErrorKind.QUOTA and stage.kind == "llm" and attempt.account_id is None:
        _move(conn, t.stage_run, run, "fail")
        if run.task_id is not None:
            _move(conn, t.task, _row(conn, t.task, lease, run.task_id), "fail")
        block_request(conn, request, "quota", at)
        return FailureOutcome(action="blocked", reason="quota")
    steps, target, target_task = failure_target(conn, request, run, registry, cause, reports)
    template_repair = (
        request.workflow == "scaffold-design"
        and run.stage_id == "scaffold_plan"
        and error_kind is ErrorKind.DESIGN_CHECK_FAIL
        and block_reason == "template_design_unsupported"
    )
    if template_repair:
        target = next(i for i, step in enumerate(steps[: run.step_index]) if step.stage_id == "system_design")
    grant = authorize_extra_attempt(
        conn,
        request,
        run.id,
        cause if cause == "temporary" or target is not None or error_kind is ErrorKind.NO_CHANGE else None,
        registry=registry,
        task_id=target_task or run.task_id,
        now=at,
    )
    if isinstance(grant, Grant) and (cause == "temporary" or error_kind is ErrorKind.NO_CHANGE):
        _retry_run(conn, lease, request, run, grant, at + timedelta(seconds=policy.backoff_s))
        return FailureOutcome(action="retry", next_run_ids=(run.id,))
    _move(conn, t.stage_run, run, "fail")
    if isinstance(grant, Grant) and target is not None:
        next_runs = route_failure(
            conn,
            request,
            steps,
            target,
            grant,
            registry,
            at,
            follow_base=policy.follow_base,
            request_values={"design_review_state": "pending", "design_review_repaired_digest": None}
            if template_repair
            else None,
        )
        return FailureOutcome(action="route", next_run_ids=next_runs)
    if run.task_id is not None:
        _move(conn, t.task, _row(conn, t.task, lease, run.task_id), "fail")
    limited = not isinstance(grant, Grant) and grant.reason == "retry_limit"
    if (
        run.stage_id == "system_design_review"
        and isinstance(grant, Refused)
        and grant.reason
        in (
            "retry_limit",
            "not_retryable",
        )
    ):
        change(
            conn,
            t.request,
            request,
            cursor=plan_after_design_review(request_steps(conn, registry, request), run.step_index),
            current_stage_id=None,
            design_review_state="unreviewed",
            updated_at=at,
        )
        next_runs = schedule_next(conn, _row(conn, t.request, lease), registry=registry, now=at)
        append_event(
            conn,
            lease.project_id,
            "design.review_state",
            _event(lease, at)
            | {"state": "unreviewed", "sameCli": None, "findings": 0, "leftAfterRepair": False},
            actor_id=None,
        )
        return FailureOutcome(action="route", reason="unreviewed", next_run_ids=next_runs)
    reason = "retry_limit" if limited else block_reason or error_kind.value
    if block_reason in (None, error_kind.value, "no_test_suite") and open_case(
        conn,
        lease,
        request,
        run,
        error_kind,
        reason,
        "failed" if limited else "blocked",
        at,
        registry=registry,
        cause=failure_cause,
    ):
        block_request(conn, request, "manager_fixing", at)
        case = conn.execute(
            select(t.manager_case).where(
                t.manager_case.c.project_id == request.project_id,
                t.manager_case.c.attempt_id == lease.attempt_id,
            )
        ).one()
        if case.state == "stopped":
            from aegisflow.manager.question import open_question

            open_question(conn, case, request, at, code=case.stop_reason, registry=registry)
            return FailureOutcome(action="blocked", reason="manager_question")
        return FailureOutcome(action="blocked", reason="manager_fixing")
    if limited:
        close_request_work(conn, request, at)
        _move(conn, t.request, request, "fail", blocked_reason="retry_limit", updated_at=at)
        return FailureOutcome(action="failed", reason="retry_limit")
    reason = block_reason or error_kind.value
    block_request(conn, request, reason, at)
    return FailureOutcome(action="blocked", reason=reason)
