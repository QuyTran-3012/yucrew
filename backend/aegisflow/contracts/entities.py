from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from aegisflow.contracts.base import (
    Contract,
    Counter,
    Flag,
    GitSha,
    Id,
    RequestKey,
    Revision,
    Sha256,
    TaskKey,
)


class RequestStatus(StrEnum):
    PLANNING = "planning"
    WAITING_APPROVAL = "waiting_approval"
    RUNNING = "running"
    PR_OPEN = "pr_open"
    MERGED = "merged"
    PAUSED = "paused"
    BLOCKED = "blocked"
    FAILED = "failed"
    CANCELLED = "cancelled"


class TaskStatus(StrEnum):
    PLANNED = "planned"
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    PAUSED = "paused"
    BLOCKED = "blocked"
    FAILED = "failed"
    CANCELLED = "cancelled"


class StageRunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    WAITING_APPROVAL = "waiting_approval"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"


class Scope(StrEnum):
    TASK = "task"
    REQUEST = "request"


class GateKind(StrEnum):
    PLAN = "plan"
    DESIGN = "design"
    PR = "pr"


class ErrorKind(StrEnum):
    QUOTA = "quota"
    AUTH = "auth"
    TIMEOUT = "timeout"
    CRASH = "crash"
    TEST_FAIL = "test_fail"
    BUDGET = "budget"
    ARTIFACT_INVALID = "artifact_invalid"
    SANDBOX_VIOLATION = "sandbox_violation"
    SCOPE_VIOLATION = "scope_violation"
    REVIEW_CHANGES = "review_changes"
    DESIGN_CHECK_FAIL = "design_check_fail"
    QA_FAIL = "qa_fail"
    DESIGN_DRIFT = "design_drift"
    PREVIEW_UNAVAILABLE = "preview_unavailable"
    ENVIRONMENT_MISSING = "environment_missing"
    SECURITY_BLOCKED = "security_blocked"
    STALE_REVISION = "stale_revision"
    RECONCILIATION_REQUIRED = "reconciliation_required"
    NO_CHANGE = "no_change"


class Request(Contract):
    request_id: Id
    project_id: Id
    key: RequestKey
    status: RequestStatus
    revision: Revision


class Task(Contract):
    task_id: Id
    project_id: Id
    request_id: Id
    key: TaskKey
    status: TaskStatus
    revision: Revision


class StageRun(Contract):
    stage_run_id: Id
    project_id: Id
    request_id: Id
    stage_id: Annotated[str, Field(pattern=r"^[a-z_]+$")]
    scope: Scope
    task_id: Id | None = None
    revision: Revision
    status: StageRunStatus

    @model_validator(mode="after")
    def validate_scope(self) -> Self:
        if (self.scope == Scope.TASK) != (self.task_id is not None):
            raise ValueError("task_id must be present exactly for task scope")
        return self


class Attempt(Contract):
    attempt_id: Id
    stage_run_id: Id
    generation: Counter
    policy_epoch: Counter
    lease_expires_at: datetime | None = None
    cli: Id | None
    model: Id | None
    effort: Literal["low", "medium", "high"] | None = None
    error_kind: ErrorKind | None = None


class Approval(Contract):
    project_id: Id
    request_id: Id
    gate_run_id: Id
    gate: GateKind
    target_id: Id
    revision: Revision
    digest: Sha256
    decision: Literal["approved", "rejected"]
    actor_id: Id
    repo: Id | None = None
    pr_number: Revision | None = None
    target_branch: Id | None = None
    base_sha: GitSha | None = None
    head_sha: GitSha | None = None
    evidence_digest: Sha256 | None = None

    @model_validator(mode="after")
    def validate_target(self) -> Self:
        fields = (
            self.repo,
            self.pr_number,
            self.target_branch,
            self.base_sha,
            self.head_sha,
            self.evidence_digest,
        )
        if self.gate == GateKind.PR:
            if any(value is None for value in fields):
                raise ValueError("PR approval requires all reviewed target fields")
        elif any(value is not None for value in fields):
            raise ValueError("PR target fields are only allowed for PR approval")
        return self


class ApprovalCarryover(Contract):
    approval_id: Id
    gate: Literal["plan", "design"]
    from_base_sha: GitSha
    to_base_sha: GitSha
    changed_paths: tuple[str, ...]
    rule_version: Id
    overlap: tuple[str, ...]
    patch_applies: Flag
    refactor_ui: Flag

    @model_validator(mode="after")
    def validate_carryover(self) -> Self:
        if self.overlap or not self.patch_applies or self.refactor_ui:
            raise ValueError("approval cannot be carried over")
        return self
