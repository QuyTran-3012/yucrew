"""Các hợp đồng trả về cho console."""

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import ConfigDict, Field, model_serializer

from aegisflow.contracts.artifacts import ArtifactEnvelope, DesignStack, Plan, SystemRecord
from aegisflow.contracts.base import Contract
from aegisflow.contracts.entities import Approval, ApprovalCarryover, Attempt, Request, StageRun, Task
from aegisflow.contracts.usage import UsageRecord
from aegisflow.orchestration.registry import Budget, RequestFlags
from aegisflow.orchestration.selector import RouteCode


class View(Contract):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    @model_serializer(mode="wrap")
    def utc_json(self, handler: Any):
        return _utc_values(handler(self))


def _utc_values(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    if isinstance(value, str) and "T" in value and value.endswith("Z"):
        try:
            parsed = datetime.fromisoformat(value[:-1] + "+00:00")
        except ValueError:
            return value
        return parsed.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    if isinstance(value, dict):
        return {key: _utc_values(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_utc_values(item) for item in value]
    return value


class ServiceHealthView(View):
    worker: Literal["ok", "lost", "never"]
    service_paused: bool = Field(alias="servicePaused")
    last_seen_at: datetime | None = Field(alias="lastSeenAt")


class VersionedView(View):
    data: Request | Task | StageRun | ApprovalCarryover | Approval | SystemRecord | ArtifactEnvelope
    revision: int
    etag: str


class QuotaWait(View):
    cli: Literal["claude", "codex"]
    since: datetime | None
    next_try_at: datetime = Field(alias="nextTryAt")
    reset_at: datetime | None = Field(alias="resetAt")


class DesignReviewStateView(View):
    state: Literal["not_needed", "pending", "reviewed", "unreviewed"]
    same_cli: bool | None = Field(alias="sameCli")
    findings: tuple[dict[str, Any], ...]
    left_after_repair: bool = Field(alias="leftAfterRepair")


class RequestView(View):
    data: Request
    revision: int
    etag: str
    title: str
    description: str | None
    workflow: str
    flags: RequestFlags
    created_at: datetime = Field(alias="createdAt")
    updated_at: datetime = Field(alias="updatedAt")
    draft: bool
    current_stage_id: str | None = Field(alias="currentStageId")
    cursor: int
    steps: tuple[dict[str, Any], ...]
    plans: tuple["PlanView", ...]
    outside_stack_choice: dict[str, Any] | None = Field(default=None, alias="outsideStackChoice")
    can_import_library: bool = Field(default=False, alias="canImportLibrary")
    design_feedback: str | None = Field(alias="designFeedback")
    design_review: DesignReviewStateView = Field(alias="designReview")
    designs: tuple[dict[str, Any], ...]
    carryovers: tuple[VersionedView, ...]
    head_sha: str | None = Field(alias="headSha")
    base_sha: str | None = Field(alias="baseSha")
    base_fetched_at: datetime | None = Field(default=None, alias="baseFetchedAt")
    base_refresh_error: str | None = Field(default=None, alias="baseRefreshError")
    previous_status: str | None = Field(alias="previousStatus")
    blocked_reason: str | None = Field(default=None, alias="blockedReason")
    waiting_for_base: bool = Field(alias="waitingForBase")
    blocked_fund: Literal["global_day", "project_day", "request", "task", "stage"] | None = Field(
        alias="blockedFund"
    )
    quota_wait: QuotaWait | None = Field(alias="quotaWait")
    merge: dict[str, Any] | None

    @model_serializer(mode="wrap")
    def serialize_base_evidence(self, handler: Any):
        values = handler(self)
        if self.base_fetched_at is None and self.base_refresh_error is None:
            values.pop("baseFetchedAt", None)
            values.pop("baseRefreshError", None)
            values.pop("base_fetched_at", None)
            values.pop("base_refresh_error", None)
        return _utc_values(values)


class SplitPieceView(View):
    task_key: str = Field(alias="taskKey")
    split_from: str = Field(alias="splitFrom")


class PlanRefinementView(View):
    approved_version: int = Field(alias="approvedVersion")
    approved_digest: str = Field(alias="approvedDigest")
    approved_plan: Plan | dict[str, Any] = Field(alias="approvedPlan")
    pieces: tuple[SplitPieceView, ...]


class PlanView(View):
    refinement: PlanRefinementView | None = None
    data: Plan | dict[str, Any]
    revision: int
    etag: str
    artifact_id: str = Field(alias="artifactId")
    created_at: datetime = Field(alias="createdAt")


class TaskView(View):
    data: Task
    revision: int
    etag: str
    title: str
    token_estimate: dict[str, Any] = Field(alias="tokenEstimate")
    retry_count: int = Field(alias="retryCount")
    retry_counts: dict[str, int] = Field(alias="retryCounts")
    retry_kind: str = Field(alias="retryKind")
    reconciled: bool
    reserved_tokens: int | None = Field(alias="reservedTokens")
    pending_tokens: int | None = Field(alias="pendingTokens")


class GateRuntime(View):
    cli: str
    available: bool
    reason: RouteCode | None


class GateView(View):
    project_id: str = Field(alias="projectId")
    request_id: str = Field(alias="requestId")
    gate_run_id: str = Field(alias="gateRunId")
    gate: str
    revision: int
    target_revision: int = Field(alias="targetRevision")
    etag: str
    digest: str
    opened_at: datetime = Field(alias="openedAt")
    closed_at: datetime | None = Field(default=None, alias="closedAt")
    closed_reason: str | None = Field(default=None, alias="closedReason")
    blockers: tuple[str, ...]
    state: Literal["pending", "decided", "closed"]
    decision_id: str | None = Field(default=None, alias="decisionId")
    decision: str | None = None
    actor: str | None = None
    decided_at: datetime | None = Field(default=None, alias="decidedAt")
    comment: str | None = None
    approval: dict[str, Any] | None = None
    active: bool | None = None
    runtime: GateRuntime | None = None
    enabled_clis: tuple[str, ...] | None = Field(default=None, alias="enabledClis")
    outside_stacks: tuple[DesignStack, ...] = Field(default=(), alias="outsideStacks")
    can_import_library: bool = Field(default=False, alias="canImportLibrary")

    @model_serializer(mode="wrap")
    def omit_inapplicable(self, handler: Any):
        values = handler(self)
        if self.state != "decided":
            for key in ("decisionId", "decision", "actor", "decidedAt", "comment", "approval", "active"):
                values.pop(key, None)
        return {
            key: value
            for key, value in values.items()
            if value is not None or (self.state == "decided" and key == "comment")
        }


class RouteSkipped(View):
    cli: str
    account_label: str | None = Field(alias="accountLabel")
    code: str


class AttemptRoute(View):
    reason: str
    skipped: tuple[RouteSkipped, ...]


class AttemptView(View):
    data: Attempt
    revision: int
    etag: str
    started_at: datetime = Field(alias="startedAt")
    ended_at: datetime | None = Field(alias="endedAt")
    usage: tuple[UsageRecord, ...] | None
    budget: Budget | None
    input_artifact_ids: tuple[str, ...] = Field(alias="inputArtifactIds")
    output_artifact_ids: tuple[str, ...] = Field(alias="outputArtifactIds")
    checkpoint: dict[str, Any] | None
    commands: tuple[dict[str, Any], ...]
    reserved_tokens: int | None = Field(alias="reservedTokens")
    pending_tokens: int | None = Field(alias="pendingTokens")
    switch_refused: str | None = Field(alias="switchRefused")
    account_label: str | None = Field(alias="accountLabel")
    route: AttemptRoute | None

    @model_serializer(mode="wrap")
    def serialize_attempt(self, handler: Any):
        values = handler(self)
        if self.usage is not None:
            values["usage"] = [record.model_dump(mode="json", exclude_unset=True) for record in self.usage]
        return _utc_values(values)


class ArtifactView(View):
    data: ArtifactEnvelope
    revision: int
    etag: str
    content: dict[str, Any]


class KnowledgeWaiting(View):
    """Version tri thức của project đang chờ chủ dự án; không phải cổng."""

    pending: int
    approved: int


class ConsoleSnapshot(View):
    project_id: str = Field(alias="projectId")
    project_name: str = Field(alias="projectName")
    repository_has_code: bool | None = Field(alias="repositoryHasCode")
    stream_seq: int = Field(alias="streamSeq")
    simulated: bool = True
    requests: tuple[RequestView, ...]
    tasks: tuple[TaskView, ...]
    gates: tuple[GateView, ...]
    stage_runs: tuple[VersionedView, ...] = Field(alias="stageRuns")
    attempts: tuple[AttemptView, ...]
    artifacts: tuple[ArtifactView, ...]
    events: tuple[dict[str, Any], ...]
    manager_decisions: tuple[dict[str, Any], ...] = Field(alias="managerDecisions")
    fleet: tuple[dict[str, Any], ...]
    command_log: tuple[dict[str, Any], ...] = Field(alias="commandLog")
    diffs: tuple[dict[str, Any], ...]
    pr_checks: tuple[dict[str, Any], ...] = Field(alias="prChecks")
    knowledge_waiting: KnowledgeWaiting | None = Field(default=None, alias="knowledgeWaiting")
