"""Ranh giới giữa worker và bộ thực thi."""

from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Literal, Protocol

from pydantic import Field

from aegisflow.contracts.artifacts import DesignScope, IntakeFacts
from aegisflow.contracts.base import Contract, FrozenMap, GitSha, Id, RequestKey, Revision, Sha256, TaskKey
from aegisflow.contracts.entities import ErrorKind
from aegisflow.contracts.usage import UsageRecord
from aegisflow.runtime.refusal import Refusal


class StageArtifact(Contract):
    id: Id
    sha256: Sha256
    content: bytes


class OwnerFeedback(Contract):
    gate: str
    comment: str | None = Field(repr=False, exclude=True)
    decision_id: Id
    threads: tuple["DesignThreadFeedback", ...] | None = Field(default=None, repr=False, exclude=True)


class DesignThreadFeedback(Contract):
    kind: Literal["component", "token", "screen", "node"]
    id: Id
    text: str = Field(repr=False, exclude=True)


class PinnedRoute(Contract):
    cli: Literal["claude", "codex"]
    model: str
    effort: Literal["low", "medium", "high"] | None = None
    account_id: Id
    account_epoch: int
    reason: str
    rule_version: str


class LastError(Contract):
    code: Annotated[str, Field(pattern=r"^[a-z][a-z_]{0,63}$")]
    items: tuple[str, ...] = Field(default=(), max_length=20)


class StageInput(Contract):
    project_id: Id
    request_id: Id
    request_key: RequestKey
    title: str
    description: str | None
    workflow: Id
    design_choice: Literal["auto", "always", "skip"] | None = None
    design_scope: DesignScope | None = None
    intake_facts: IntakeFacts | None = None
    touches_ui: bool
    touches_backend: bool
    stage_id: Id
    cli: str | None = None
    route: PinnedRoute | None = None
    task_key: TaskKey | None
    run_id: Id
    attempt_id: Id
    generation: Revision
    policy_epoch: int = 0
    plan_version: Revision
    base_sha: GitSha
    carried_bases: tuple[GitSha, ...] = ()
    head_sha: GitSha | None
    snapshot_id: Id
    artifacts: FrozenMap[str, StageArtifact]
    feedback: FrozenMap[str, StageArtifact] = Field(default_factory=dict, validate_default=True)
    owner_feedback: OwnerFeedback | None = None
    manager_note: str | None = Field(default=None, max_length=1500, repr=False)
    fresh_environment: bool = False
    last_error: LastError | None = None
    previous_plan: bytes | None = Field(default=None, repr=False, exclude=True)


class StageResult(Contract):
    receipts: tuple[UsageRecord, ...] = ()
    usage_complete: bool = True
    model_called: bool = True
    error_kind: ErrorKind | None = None
    cause: LastError | None = None
    refusal: Refusal | None = None
    # Mã nói rõ hơn error_kind khi lỗi này chặn request.
    block_reason: Annotated[str, Field(pattern=r"^[a-z][a-z_]{0,63}$")] | None = None
    head_sha: GitSha | None = None
    unfinished: bytes | None = Field(default=None, repr=False, exclude=True)


class AdapterStopped(Exception):
    pass


class StageAdapter(Protocol):
    def run(self, stage_input: StageInput, output_dir: Path, stop: Callable[[], bool]) -> StageResult: ...
