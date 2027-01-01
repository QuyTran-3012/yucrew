"""Báo cáo kiểm thử theo snapshot của request."""

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import func, literal, select, true

from aegisflow.api.decisions import missing
from aegisflow.api.security import require_actor, require_project
from aegisflow.api.sessions import Actor
from aegisflow.contracts.artifacts import Acceptance, Evidence, Plan, Security, Verify
from aegisflow.contracts.base import Contract
from aegisflow.contracts.impact import ImpactResult
from aegisflow.db import tables as t
from aegisflow.quality.artifact_rows import artifact_rows
from aegisflow.quality.criteria import VerifyRecord, build_matrix
from aegisflow.quality.seal import Reason

router = APIRouter()


class CriterionView(Contract):
    id: str
    text: str
    how: Literal["test", "manual", "metric"]
    required: bool
    suite: str | None
    testId: str | None
    result: Literal["pass", "fail", "unverified"]


class SuiteView(Contract):
    id: str
    executed: int
    passed: int
    failed: int
    skipped: int
    previousExecuted: int | None


class FindingView(Contract):
    tool: str
    rule: str
    file: str
    line: int
    severity: str
    status: str


class RelatedTestSummary(Contract):
    executed: int
    passed: int
    failed: int
    skipped: int


class TaskImpactView(Contract):
    taskKey: str
    current: ImpactResult
    previous: ImpactResult | None
    relatedTests: RelatedTestSummary | None
    currentReturned: bool
    previousReturned: bool


class TestReportView(Contract):
    headSha: str | None
    impacts: tuple[TaskImpactView, ...]
    impactsTruncated: bool
    state: Literal["sealed", "refused", "waiting"]
    criteria: tuple[CriterionView, ...]
    suites: tuple[SuiteView, ...]
    verifiedSha: str | None
    verifiedAt: datetime | None
    findings: tuple[FindingView, ...]
    scanned: bool
    reasons: tuple[Reason, ...]
    truncated: bool


@router.get("/api/v1/projects/{project_id}/requests/{request_id}/test-report")
def test_report(
    project_id: str, request_id: str, http: Request, actor: Annotated[Actor, Depends(require_actor)]
) -> TestReportView:
    if "\x00" in project_id or "\x00" in request_id:
        raise missing()
    with http.app.state.engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
        require_project(actor, project_id, conn)
        request = conn.execute(
            select(t.request).where(t.request.c.project_id == project_id, t.request.c.id == request_id)
        ).first()
        if request is None:
            raise missing()
        rows = list(artifact_rows(conn, request, ("acceptance", "verify", "security", "evidence")))
        repair_run = t.stage_run.alias("impact_repair_run")
        returned = (
            select(literal(1))
            .select_from(
                t.manager_case.join(
                    repair_run,
                    (repair_run.c.project_id == t.manager_case.c.project_id)
                    & (repair_run.c.id == t.manager_case.c.repair_run_id),
                )
            )
            .where(
                t.manager_case.c.project_id == t.artifact.c.project_id,
                t.manager_case.c.request_id == t.artifact.c.request_id,
                t.manager_case.c.stage_run_id == t.artifact.c.stage_run_id,
                t.manager_case.c.attempt_id == t.artifact.c.attempt_id,
                t.manager_case.c.action == "back_to_task",
                repair_run.c.task_id == t.artifact.c.task_id,
            )
            .correlate(t.artifact)
            .exists()
        )
        ranked = (
            select(
                t.task.c.key.label("task_key"),
                t.artifact.c.content,
                returned.label("returned"),
                func.row_number()
                .over(
                    partition_by=t.artifact.c.task_id,
                    order_by=(
                        t.stage_run.c.seq.desc(),
                        t.artifact.c.created_at.desc(),
                        t.artifact.c.revision.desc(),
                        t.artifact.c.id.desc(),
                    ),
                )
                .label("position"),
            )
            .join(
                t.stage_run,
                (t.stage_run.c.project_id == t.artifact.c.project_id)
                & (t.stage_run.c.id == t.artifact.c.stage_run_id),
            )
            .join(
                t.task,
                (t.task.c.project_id == t.artifact.c.project_id) & (t.task.c.id == t.artifact.c.task_id),
            )
            .where(
                t.artifact.c.project_id == project_id,
                t.artifact.c.request_id == request_id,
                t.artifact.c.kind == "verify",
                t.artifact.c.scope == "task",
                t.artifact.c.content["impact"].astext.is_not(None),
            )
            .subquery()
        )
        limited = (
            select(ranked)
            .where(ranked.c.position <= 2)
            .order_by(ranked.c.task_key, ranked.c.position)
            .limit(402)
            .subquery()
        )
        plan_payload = (
            select(t.plan.c.payload)
            .where(t.plan.c.project_id == project_id, t.plan.c.request_id == request_id)
            .order_by(t.plan.c.version.desc())
            .limit(1)
            .scalar_subquery()
        )
        anchor = select(literal(1)).subquery()
        impact_rows = conn.execute(
            select(limited, plan_payload.label("plan_payload"))
            .select_from(anchor.outerjoin(limited, true()))
            .order_by(limited.c.task_key, limited.c.position)
        ).all()
        plan_data = impact_rows[0].plan_payload
        stages = tuple(
            name
            for name, stage in http.app.state.registry.stages.items()
            if any(output.name == "review" for output in stage.all_outputs)
        )
        attempt = conn.execute(
            select(t.attempt.c.id, t.attempt.c.ended_at)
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
        payload = None
        if attempt is not None and attempt.ended_at is not None:
            payload = conn.scalar(
                select(t.event.c.payload)
                .where(
                    t.event.c.project_id == project_id,
                    t.event.c.type == "stage.failed",
                    t.event.c.payload["attemptId"].astext == attempt.id,
                )
                .order_by(t.event.c.stream_seq.desc())
                .limit(1)
            )
    impacts: dict[str, list[tuple[ImpactResult, RelatedTestSummary | None, bool]]] = {}
    for row in impact_rows:
        if row.task_key is not None:
            summary = None
            try:
                verify = Verify.model_validate(row.content)
                related = tuple(s for s in verify.suites if s.id.startswith("related-"))
                if related:
                    summary = RelatedTestSummary(
                        executed=sum(s.executed for s in related),
                        passed=sum(s.passed for s in related),
                        failed=sum(s.failed for s in related),
                        skipped=sum(s.skipped for s in related),
                    )
            except (ValidationError, TypeError):
                pass
            impacts.setdefault(row.task_key, []).append(
                (ImpactResult.model_validate(row.content["impact"]), summary, row.returned)
            )
    impact_items = tuple(impacts.items())
    acceptance_row = next((r for r in reversed(rows) if r.kind == "acceptance"), None)
    acceptance = Acceptance.model_validate(acceptance_row.content) if acceptance_row else None
    head = request.head_sha
    current = [r for r in rows if head is not None and r.head_sha == head]
    evidence_row = next((r for r in reversed(current) if r.kind == "evidence"), None)
    verifies = [
        r
        for r in current
        if r.kind == "verify" and r.scope == "request" and r.content.get("scope") == "request"
    ]
    verify_row = verifies[-1] if verifies else None
    verify = Verify.model_validate(verify_row.content) if verify_row else None
    history = [
        r for r in rows if r.kind == "verify" and r.scope == "request" and r.content.get("scope") == "request"
    ]
    prior = history[: history.index(verify_row)] if verify_row is not None else []
    previous = Verify.model_validate(prior[-1].content) if prior else None
    security_row = next((r for r in reversed(current) if r.kind == "security" and r.scope == "request"), None)
    security = Security.model_validate(security_row.content) if security_row else None
    results: dict[str, str] = {}
    if evidence_row:
        results = {c.id: c.result for c in Evidence.model_validate(evidence_row.content).criteria}
    elif acceptance and verify and verify_row is not None and plan_data and head:
        matrix = build_matrix(
            Plan.model_validate(plan_data),
            acceptance,
            head_sha=head,
            final=VerifyRecord(artifact_id=verify_row.id, verify=verify),
            tasks=(),
        )
        results = {c.id: c.result for c in matrix}
    criteria = acceptance.criteria if acceptance else ()
    previous_counts = {s.id: s.executed for s in previous.suites} if previous else {}
    reasons: tuple[Reason, ...] = ()
    state: Literal["sealed", "refused", "waiting"] = "sealed" if evidence_row else "waiting"
    if not evidence_row and payload is not None and "reasons" in payload:
        state = "refused"
        try:
            reasons = TypeAdapter(tuple[Reason, ...]).validate_python(payload["reasons"])
            if not reasons:
                reasons = (Reason(code="unknown", items=()),)
        except (ValidationError, TypeError):
            reasons = (Reason(code="unknown", items=()),)
    findings = security.findings if security else ()
    return TestReportView(
        headSha=head,
        impacts=tuple(
            TaskImpactView(
                taskKey=key,
                current=values[0][0],
                previous=values[1][0] if len(values) > 1 else None,
                relatedTests=values[0][1],
                currentReturned=values[0][2],
                previousReturned=values[1][2] if len(values) > 1 else False,
            )
            for key, values in impact_items[:200]
        ),
        impactsTruncated=len(impact_items) > 200,
        state=state,
        criteria=tuple(
            CriterionView(
                id=c.id,
                text=c.text,
                how=c.how_to_check,
                required=c.required,
                suite=c.test.suite if c.test else None,
                testId=c.test.test_id if c.test else None,
                result=(
                    "pass"
                    if results.get(c.id) == "pass"
                    else "fail"
                    if results.get(c.id) == "fail"
                    else "unverified"
                ),
            )
            for c in criteria[:200]
        ),
        suites=tuple(
            SuiteView(
                id=s.id,
                executed=s.executed,
                passed=s.passed,
                failed=s.failed,
                skipped=s.skipped,
                previousExecuted=previous_counts.get(s.id),
            )
            for s in verify.suites
        )
        if verify
        else (),
        verifiedSha=verify_row.head_sha if verify_row else None,
        verifiedAt=verify_row.created_at if verify_row else None,
        findings=tuple(FindingView(**f.model_dump()) for f in findings[:500]),
        scanned=security is not None,
        reasons=reasons,
        truncated=len(criteria) > 200 or len(findings) > 500,
    )
