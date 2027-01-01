"""Chạy QA trình duyệt với đúng bộ ảnh đã duyệt."""

import hashlib
import logging
from pathlib import Path

from sqlalchemy import select

from aegisflow.api.blobs import BlobStore
from aegisflow.context.config import ContextConfig
from aegisflow.contracts.artifacts import ContextPack, DesignCheck, Plan, Prototype, parse_artifact
from aegisflow.contracts.entities import ErrorKind
from aegisflow.db import tables as t
from aegisflow.delivery.candidate import DeliveryRejected
from aegisflow.delivery.git import GitFailed
from aegisflow.design.baselines import Baseline, load_baseline, read_image
from aegisflow.design.errors import DesignRejected
from aegisflow.design.qa_stage import run_browser_qa
from aegisflow.execution.adapter import StageInput, StageResult
from aegisflow.execution.stage_runtime import safe_detail, stage_environment
from aegisflow.execution.task_source import load_candidate
from aegisflow.manager.plan_approval import approved_plan
from aegisflow.orchestration.outputs import file_name
from aegisflow.orchestration.registry import Registry, RequestFlags
from aegisflow.runtime.docker import Docker
from aegisflow.settings import Settings

log = logging.getLogger(__name__)


def _baseline_mode(conn, registry: Registry, stage_input: StageInput) -> str | None:
    workflow = registry.workflows[stage_input.workflow]
    if stage_input.touches_ui and workflow.baseline_from_base:
        return "base"
    row = conn.execute(
        select(
            t.request.c.has_approved_baseline,
            t.request.c.design_choice,
            t.request.c.design_scope,
            t.request.c.intake_facts,
        ).where(t.request.c.project_id == stage_input.project_id, t.request.c.id == stage_input.request_id)
    )
    row = row.first()
    baseline = row.has_approved_baseline if row else False
    if stage_input.touches_ui and baseline:
        return "provided"
    flags = RequestFlags(
        touches_ui=stage_input.touches_ui,
        touches_backend=stage_input.touches_backend,
        has_approved_baseline=bool(baseline),
        design_choice=row.design_choice if row else None,
        design=row.design_scope if row else None,
        design_large=bool(row and row.intake_facts and row.intake_facts.get("large")),
    )
    if workflow.design.stages and registry.condition(workflow.design.when, stage_input.workflow, flags):
        return "design"
    return None


def _artifact_content(store: BlobStore, row) -> bytes:
    with store.open(row.blob_sha256) as handle:
        content = handle.read()
    if hashlib.sha256(content).hexdigest() != row.sha256 or row.sha256 != row.blob_sha256:
        raise ValueError("artifact_corrupt")
    return content


def _approved_design(conn, store: BlobStore, stage_input: StageInput):
    approved = conn.execute(
        select(t.approval.c.digest, t.approval.c.gate_run_id)
        .where(
            t.approval.c.project_id == stage_input.project_id,
            t.approval.c.request_id == stage_input.request_id,
            t.approval.c.gate == "design",
            t.approval.c.decision == "approved",
            t.approval.c.active.is_(True),
        )
        .order_by(t.approval.c.decided_at.desc(), t.approval.c.id.desc())
        .limit(1)
    ).first()
    if approved is None:
        raise DesignRejected("baseline_missing")
    row = conn.execute(
        select(t.artifact, t.attempt.c.input_artifact_ids)
        .join(
            t.stage_run,
            (t.stage_run.c.project_id == t.artifact.c.project_id)
            & (t.stage_run.c.id == t.artifact.c.stage_run_id),
        )
        .join(
            t.attempt,
            (t.attempt.c.project_id == t.artifact.c.project_id) & (t.attempt.c.id == t.artifact.c.attempt_id),
        )
        .where(
            t.artifact.c.project_id == stage_input.project_id,
            t.artifact.c.request_id == stage_input.request_id,
            t.artifact.c.kind == "design_check",
            t.artifact.c.sha256 == approved.digest,
            t.stage_run.c.status == "succeeded",
            t.stage_run.c.reason.is_distinct_from("superseded"),
        )
        .limit(1)
    ).first()
    if row is None:
        raise DesignRejected("baseline_missing")
    try:
        check = parse_artifact("design_check", _artifact_content(store, row))
    except (ValueError, TypeError, OSError):
        raise DesignRejected("baseline_missing") from None
    if not isinstance(check, DesignCheck) or not check.passed or not check.baseline_digest:
        raise DesignRejected("baseline_missing")
    prototype_row = conn.execute(
        select(t.artifact)
        .where(
            t.artifact.c.project_id == stage_input.project_id,
            t.artifact.c.request_id == stage_input.request_id,
            t.artifact.c.id.in_(row.input_artifact_ids),
            t.artifact.c.kind == "prototype",
        )
        .limit(1)
    ).first()
    if prototype_row is None:
        raise DesignRejected("baseline_missing")
    try:
        prototype = parse_artifact("prototype", _artifact_content(store, prototype_row))
    except (ValueError, TypeError, OSError):
        raise DesignRejected("baseline_missing") from None
    if not isinstance(prototype, Prototype):
        raise DesignRejected("baseline_missing")
    return check, prototype


def approved_baseline(
    conn, store: BlobStore, registry: Registry, stage_input: StageInput, plan: Plan
) -> Baseline:
    digest = None
    mode = _baseline_mode(conn, registry, stage_input)
    if mode in ("base", "provided"):
        digest = plan.baseline_digest
    elif mode == "design":
        check, _ = _approved_design(conn, store, stage_input)
        digest = check.baseline_digest
    if not digest:
        raise DesignRejected("baseline_missing")
    baseline = load_baseline(
        conn, project_id=stage_input.project_id, request_id=stage_input.request_id, digest=digest
    )
    if baseline is None or (mode == "provided" and baseline.source != "provided"):
        raise DesignRejected("baseline_missing")
    return baseline


def _approved_plan(engine, store: BlobStore, stage_input: StageInput) -> Plan:
    with engine.connect() as conn:
        accepted = approved_plan(
            conn, stage_input.project_id, stage_input.request_id, version=stage_input.plan_version
        )
        if accepted is None:
            raise DeliveryRejected("dependency_invalid")
        if accepted.plan.derived_from is not None:
            return Plan.model_validate(accepted.plan.payload)

        row = conn.execute(
            select(t.plan.c.payload, t.plan.c.artifact_id, t.artifact)
            .join(
                t.artifact,
                (t.artifact.c.project_id == t.plan.c.project_id)
                & (t.artifact.c.request_id == t.plan.c.request_id)
                & (t.artifact.c.id == t.plan.c.artifact_id),
            )
            .where(
                t.plan.c.project_id == stage_input.project_id,
                t.plan.c.request_id == stage_input.request_id,
                t.plan.c.version == stage_input.plan_version,
            )
        ).first()
    if row is None:
        raise DeliveryRejected("dependency_invalid")
    try:
        content = _artifact_content(store, row)
        plan = parse_artifact("plan", content)
    except (ValueError, TypeError, OSError):
        raise DeliveryRejected("dependency_invalid") from None
    if (
        not isinstance(plan, Plan)
        or plan.version != stage_input.plan_version
        or plan.model_dump(mode="json") != row.payload
    ):
        raise DeliveryRejected("dependency_invalid")
    return plan


def run_qa_stage(
    engine,
    store: BlobStore,
    settings: Settings,
    registry: Registry,
    context_config: ContextConfig,
    *,
    root: Path,
    docker: Docker | None,
    stage_input: StageInput,
    output_dir: Path,
    stop,
    clone: Path,
    qa_runner=run_browser_qa,
) -> StageResult:
    try:
        plan = _approved_plan(engine, store, stage_input)
    except (DeliveryRejected, GitFailed):
        return StageResult(error_kind=ErrorKind.ARTIFACT_INVALID, model_called=False)
    try:
        with engine.connect() as conn:
            baseline = approved_baseline(conn, store, registry, stage_input, plan)
            prototype = (
                _approved_design(conn, store, stage_input)[1]
                if _baseline_mode(conn, registry, stage_input) == "design"
                else None
            )
    except DesignRejected as error:
        safe_detail(error.code)
        return StageResult(error_kind=ErrorKind.ENVIRONMENT_MISSING, model_called=False)
    try:
        candidate = load_candidate(engine, store, clone=clone, stage_input=stage_input)
    except (DeliveryRejected, GitFailed):
        return StageResult(error_kind=ErrorKind.ARTIFACT_INVALID, model_called=False)
    environment = stage_environment(
        engine, settings, context_config, root=root, docker=docker, clone=clone, stage_input=stage_input
    )
    if environment is None:
        log.info("system_stage environment_missing")
        return StageResult(error_kind=ErrorKind.ENVIRONMENT_MISSING, model_called=False)
    config, tools, pack, grant, install = environment
    if not isinstance(pack, ContextPack):
        safe_detail("context_pack_invalid")
        return StageResult(error_kind=ErrorKind.ENVIRONMENT_MISSING, model_called=False)
    outcome = qa_runner(
        docker=docker,
        clone=clone,
        base_sha=stage_input.base_sha,
        candidate_sha=candidate.head_sha,
        plan=plan,
        pack=pack,
        prototype=prototype,
        workflow=stage_input.workflow,
        config=config,
        tools=tools,
        install=install,
        baseline=baseline,
        read_expected=lambda key: read_image(store, baseline, key),
        grant=grant,
        stop=stop,
        deadline_s=900,
    )
    safe_detail(outcome.outcome.detail)
    if outcome.outcome.error_kind is ErrorKind.ENVIRONMENT_MISSING:
        return StageResult(error_kind=ErrorKind.ENVIRONMENT_MISSING, model_called=False)
    if set(outcome.outcome.outputs) != {"browser_qa.json", "screenshots"}:
        return StageResult(error_kind=ErrorKind.ARTIFACT_INVALID, model_called=False)
    for name, content in outcome.outcome.outputs.items():
        (output_dir / file_name(name.removesuffix(".json"))).write_bytes(content)
    return StageResult(head_sha=candidate.head_sha, error_kind=outcome.outcome.error_kind, model_called=False)
