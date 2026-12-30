"""So sánh với AI Office. Không có bản xuất hoặc thiếu số liệu thì cột là "chưa đo", không phải 0."""

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Request

from aegisflow.api.evaluations import Measure, Reader, measure
from aegisflow.api.views import View
from aegisflow.delivery.decision import Summary
from aegisflow.evaluation.office import Comparison, GroupStats, WorkflowComparison
from aegisflow.evaluation.store import latest_receipt

router = APIRouter(prefix="/api/v1/evaluations")


class GroupView(View):
    planned: Measure
    compared: Measure
    succeeded: Measure
    successRate: Measure
    firstPassRate: Measure
    medianRepairRounds: Measure
    medianTokensPerCase: Measure
    p90TokensPerCase: Measure
    totalTokens: Measure
    tokensPerSuccess: Measure
    missingUsageShare: Measure
    missingCacheShare: Measure
    medianActiveSeconds: Measure
    medianWaitingSeconds: Measure


class WorkflowView(View):
    workflow: str
    aegisflow: GroupView
    aiOffice: GroupView
    verdict: Literal["better", "worse", "inconclusive"]
    reasons: tuple[str, ...]


class OfficeHistory(View):
    """Số liệu nền của AI Office, không phải nhóm đối chứng."""

    workflow: str
    requests: Measure
    succeeded: Measure
    successRate: Measure
    firstPassRate: Measure
    medianRepairRounds: Measure
    totalTokens: Measure
    tokensPerSuccess: Measure
    medianTokensPerRequest: Measure
    p90TokensPerRequest: Measure
    missingUsageShare: Measure


class OfficeView(View):
    state: Literal["measured", "not_measured"]
    recordedAt: datetime | None
    overall: WorkflowView
    workflows: tuple[WorkflowView, ...]
    history: tuple[OfficeHistory, ...]
    sharedTokens: Measure
    conflictingRuns: Measure


def _snake(name: str) -> str:
    return "".join(f"_{c.lower()}" if c.isupper() else c for c in name)


def _group(stats: GroupStats | None) -> GroupView:
    return GroupView(**{name: measure(getattr(stats, _snake(name), None)) for name in GroupView.model_fields})


def _workflow(name: str, item: WorkflowComparison | None) -> WorkflowView:
    # Bên trái của phép ghép luôn là AegisFlow (import_command.SYSTEMS).
    return WorkflowView(
        workflow=name,
        aegisflow=_group(item.left if item else None),
        aiOffice=_group(item.right if item else None),
        verdict=item.verdict if item else "inconclusive",
        reasons=item.reasons if item else ("not_measured",),
    )


def _history(workflow: str, summary: Summary) -> OfficeHistory:
    names = [name for name in OfficeHistory.model_fields if name != "workflow"]
    return OfficeHistory(workflow=workflow, **{n: measure(getattr(summary, _snake(n))) for n in names})


@router.get("/office", response_model=OfficeView)
def office(http: Request, actor: Reader) -> OfficeView:
    with http.app.state.engine.connect() as conn:
        row = latest_receipt(conn, "office")
    data = Comparison.model_validate(row.payload) if row else None
    compared = {item.workflow: item for item in data.workflows} if data else {}
    names = (*http.app.state.registry.workflows, *sorted(compared.keys() - http.app.state.registry.workflows))
    return OfficeView(
        state="measured" if data else "not_measured",
        recordedAt=row.created_at if row else None,
        overall=_workflow("overall", data.overall if data else None),
        workflows=tuple(_workflow(name, compared.get(name)) for name in names),
        history=tuple(_history(item.workflow, item.summary) for item in data.history) if data else (),
        sharedTokens=measure(data.shared.tokens if data else None),
        conflictingRuns=measure(data.conflicting_run_count if data else None),
    )
