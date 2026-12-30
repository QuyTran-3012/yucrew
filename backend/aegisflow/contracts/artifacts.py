"""Hợp đồng artifact và kiểm tra bằng chứng độc lập với dịch vụ."""

import json
import re
import unicodedata
from collections.abc import Collection, Mapping
from datetime import datetime
from graphlib import CycleError, TopologicalSorter
from types import MappingProxyType
from typing import Annotated, Any, Literal, Self

from pydantic import AfterValidator, Field, ValidationError, model_validator

from aegisflow.contracts.base import (
    Contract,
    Counter,
    Flag,
    FrozenMap,
    GitSha,
    Id,
    Revision,
    Sha256,
    TaskKey,
    Text,
    digest_of,
)
from aegisflow.contracts.entities import Scope


def _repo_path(value: str, *, glob: bool = False) -> str:
    if (
        not value
        or value.startswith("/")
        or re.match(r"^[a-zA-Z]:", value)
        or "\\" in value
        or any(unicodedata.category(char) == "Cc" for char in value)
        or any(part in ("", ".", "..") or part.lower() == ".git" for part in value.split("/"))
        or (not glob and any(char in value for char in "*?"))
    ):
        raise ValueError("invalid repository path")
    return value


def _url_path(value: str) -> str:
    if (
        not value.startswith("/")
        or "//" in value
        or ".." in value
        or "\\" in value
        or "?" in value
        or "#" in value
        or any(unicodedata.category(char) == "Cc" for char in value)
    ):
        raise ValueError("invalid URL path")
    return value


type RepoPath = Annotated[str, AfterValidator(_repo_path)]
type UrlPath = Annotated[str, AfterValidator(_url_path)]
type AllowedFile = Annotated[str, AfterValidator(lambda value: _repo_path(value, glob=True))]
type ExitCode = Annotated[int, Field(strict=True)]
type Number = Annotated[float, Field(strict=True, allow_inf_nan=False)]
type Duration = Annotated[Number, Field(ge=0)]
type Ratio = Annotated[Number, Field(ge=0, le=1)]
type Result = Literal["pass", "fail", "skip", "unverified"]
type PreviewMode = Literal["route", "storybook", "static_html"]
type SystemKind = Literal["approval", "merge_receipt", "checkpoint"]
type TokenValue = str | ExitCode | Number | Flag | None | tuple[TokenValue, ...] | FrozenMap[Id, TokenValue]

MAX_ARTIFACT_BYTES = 5 * 1024 * 1024
BLOB_KINDS = frozenset({"diff", "plan_md", "requirements", "design_spec", "patch", "screenshots"})
# Diff dở của lượt bị ngắt: không stage nào khai báo tên này nên nó không là đầu vào hay đầu ra.
UNFINISHED_DIFF = "unfinished_diff"
TEXT_KINDS = BLOB_KINDS | {UNFINISHED_DIFF}
SYSTEM_OWNERS: Mapping[str, str] = MappingProxyType(
    {"approval": "api", "merge_receipt": "worker", "checkpoint": "worker"}
)


class ArtifactError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def requires_head(kind: str) -> bool:
    return kind in {"verify", "browser_qa", "security", "review", "evidence", "pr"}


class ArtifactEnvelope(Contract):
    id: Id
    kind: Id
    schema_version: Revision
    project_id: Id
    request_id: Id
    scope: Scope
    task_id: Id | None = None
    stage_run_id: Id
    attempt_id: Id
    base_sha: GitSha
    snapshot_id: Id
    sha256: Sha256
    created_at: datetime
    head_sha: GitSha | None = None

    @model_validator(mode="after")
    def validate_envelope(self) -> Self:
        if (self.scope == Scope.TASK) != (self.task_id is not None):
            raise ValueError("task_id required exactly for task scope")
        if self.kind not in ARTIFACT_KINDS and self.kind not in TEXT_KINDS:
            raise ValueError("unknown artifact kind")
        if self.scope == Scope.REQUEST and requires_head(self.kind) and self.head_sha is None:
            raise ValueError("final evidence requires head_sha")
        return self


class TestCheck(Contract):
    suite: Id
    test_id: Id


class MetricCheck(Contract):
    unit: Id
    comparator: Literal["<", "<=", "==", "!=", ">=", ">"]
    threshold: Number
    measurement_scope: Id
    sample: Id
    environment: Id


class ManualCheck(Contract):
    authorized_actor: Id
    observation: Text
    receipt_scope: Literal["snapshot", "head"]


class Criterion(Contract):
    id: Id
    text: Text
    how_to_check: Literal["test", "manual", "metric"]
    required: Flag
    expected: Text
    producer: Id | None = None
    scope: Scope
    check_revision: Revision
    evidence_source: Id
    test: TestCheck | None = None
    metric: MetricCheck | None = None
    manual: ManualCheck | None = None

    @model_validator(mode="after")
    def validate_check(self) -> Self:
        checks = {"test": self.test, "metric": self.metric, "manual": self.manual}
        if any((value is not None) != (kind == self.how_to_check) for kind, value in checks.items()):
            raise ValueError("criterion requires exactly its declared check")
        if self.required and self.producer is None:
            raise ValueError("required criterion needs a producer")
        return self


class Acceptance(Contract):
    criteria: tuple[Criterion, ...]

    @model_validator(mode="after")
    def validate_ids(self) -> Self:
        if len({item.id for item in self.criteria}) != len(self.criteria):
            raise ValueError("duplicate criterion id")
        return self


def check_criterion_producers(
    acceptance: Acceptance, available_producers: Collection[str]
) -> tuple[str, ...]:
    return tuple(
        item.id for item in acceptance.criteria if item.required and item.producer not in available_producers
    )


class RuleSource(Contract):
    path: RepoPath
    sha256: Sha256


class Component(Contract):
    name: Id
    path: RepoPath


class DesignSystem(Contract):
    token_sources: tuple[RepoPath, ...]
    tokens: FrozenMap[Id, TokenValue]
    components: tuple[Component, ...]
    preview_mode: PreviewMode


class Framework(Contract):
    name: Id
    version: Id


class StackSignal(Contract):
    source: RepoPath
    evidence: Text


class Stack(Contract):
    lang: tuple[Id, ...]
    framework: tuple[Framework, ...]
    ui: tuple[Id, ...]
    db: tuple[Id, ...]
    test: tuple[Id, ...]
    signals: tuple[StackSignal, ...]


class ContextPack(Contract):
    base_sha: GitSha
    summary: Text
    tree: tuple[RepoPath, ...]
    symbols: FrozenMap[RepoPath, tuple[Id, ...]]
    commands: FrozenMap[Literal["test", "lint", "typecheck", "build", "dev"], Text]
    rule_sources: tuple[RuleSource, ...]
    size_bytes: Counter
    config_digest: Sha256
    extractor_version: Id
    design_system: DesignSystem
    stack: Stack


class TaskUi(Contract):
    routes: tuple[UrlPath, ...]
    states: tuple[Id, ...]
    new_components: tuple[RepoPath, ...]
    preview_files: tuple[RepoPath, ...]


class Skill(Contract):
    id: Id
    stage: Id
    reason: Text
    source: Literal["auto", "plan"]
    cli: Id
    sha256: Sha256


class PlanTask(Contract):
    key: TaskKey
    title: Text
    goal: Text
    allowed_files: Annotated[tuple[AllowedFile, ...], Field(min_length=1)]
    depends_on: tuple[TaskKey, ...]
    tests: tuple[Text, ...]
    criteria: tuple[Id, ...]
    touches_ui: Flag
    touches_backend: Flag
    risk: Literal["low", "med", "high"]
    ui: TaskUi | None = None
    skills: tuple[Skill, ...]
    file_templates: tuple[Id, ...] = Field(default=(), max_length=8, exclude_if=lambda value: not value)

    @model_validator(mode="after")
    def validate_ui(self) -> Self:
        if len(set(self.file_templates)) != len(self.file_templates):
            raise ValueError("duplicate_file_templates")
        if self.touches_ui != (self.ui is not None):
            raise ValueError("ui required exactly when touches_ui")
        return self


class MissingSkill(Contract):
    stack_item: Id
    note: Text


class OutsideLibrary(Contract):
    name: Annotated[
        str,
        Field(strict=True, min_length=1, max_length=200, pattern=r"^(?:@[A-Za-z0-9._-]+/)?[A-Za-z0-9._-]+$"),
    ]
    ecosystem: Literal["npm", "pypi", "cargo"]
    purpose: Annotated[str, Field(strict=True, min_length=1, max_length=500, pattern=r"\S")]
    reason: Annotated[str, Field(strict=True, min_length=1, max_length=1000, pattern=r"\S")]


class Plan(Contract):
    version: Revision
    digest: Sha256
    base_sha: GitSha
    workflow: Id
    acceptance_digest: Sha256
    config_digest: Sha256
    baseline_digest: Sha256 | None = None
    tasks: Annotated[tuple[PlanTask, ...], Field(min_length=1)]
    required_suites: tuple[Id, ...]
    missing_skills: tuple[MissingSkill, ...]
    suggested_type: Id | None = None
    package_policy: Literal["declared-v1"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    outside_library: tuple[OutsideLibrary, ...] = Field(
        default=(), max_length=20, exclude_if=lambda value: not value
    )

    @model_validator(mode="after")
    def validate_graph(self) -> Self:
        keys = {task.key for task in self.tasks}
        if len(keys) != len(self.tasks):
            raise ValueError("duplicate task key")
        if any(dependency not in keys for task in self.tasks for dependency in task.depends_on):
            raise ValueError("unknown dependency")
        try:
            tuple(TopologicalSorter({task.key: task.depends_on for task in self.tasks}).static_order())
        except CycleError:
            raise ValueError("dependency cycle") from None
        return self


def validate_plan(plan: Plan, acceptance: Acceptance) -> None:
    if plan.acceptance_digest != digest_of(acceptance):
        raise ArtifactError("acceptance_digest_mismatch")
    known = {item.id for item in acceptance.criteria}
    covered = {criterion for task in plan.tasks for criterion in task.criteria}
    required = {item.id for item in acceptance.criteria if item.required}
    if not covered <= known or not required <= covered:
        raise ArtifactError("criterion_coverage")


class Repro(Contract):
    test_id: Id
    file: RepoPath
    test_sha256: Sha256
    command: Text
    exit_code: ExitCode
    failure_signature: Text
    output_tail: str
    failed_before_fix: Flag

    @model_validator(mode="after")
    def validate_failure(self) -> Self:
        if not self.failed_before_fix or self.exit_code == 0:
            raise ValueError("repro must demonstrate failure before fix")
        return self


class ProposedToken(Contract):
    name: Id
    value: TokenValue
    why: Text


class Tokens(Contract):
    used: FrozenMap[Id, TokenValue]
    proposed: tuple[ProposedToken, ...]
    digest: Sha256


class PrototypeComponents(Contract):
    reused: tuple[Id, ...]
    created: tuple[Component, ...]


class PrototypeChange(Contract):
    path: RepoPath
    task_key: TaskKey


class Prototype(Contract):
    mode: PreviewMode
    preview_urls: tuple[Id, ...]
    states: tuple[Id, ...]
    components: PrototypeComponents
    preview_only_files: tuple[RepoPath, ...]
    changes: tuple[PrototypeChange, ...]
    patch_sha256: Sha256
    snapshot_id: Id


class HardcodedValue(Contract):
    file: RepoPath
    line: Revision
    value: Text


class AxeFinding(Contract):
    rule: Id
    impact: Literal["minor", "moderate", "serious", "critical"]
    target: Text


class Screenshot(Contract):
    comparison_key: Id
    path: RepoPath
    sha256: Sha256


class DesignCheck(Contract):
    baseline_digest: Sha256 | None = None
    hardcoded_values: tuple[HardcodedValue, ...]
    axe: tuple[AxeFinding, ...]
    console_errors: tuple[Text, ...]
    screenshots: tuple[Screenshot, ...]
    passed: Flag

    @model_validator(mode="after")
    def validate_passed(self) -> Self:
        if self.passed and (not self.screenshots or self.hardcoded_values or self.axe or self.console_errors):
            raise ValueError("design check contradicts findings")
        return self


class BrowserRoute(Contract):
    url: Id
    console_errors: tuple[Text, ...]
    request_errors: tuple[Text, ...]
    axe: tuple[AxeFinding, ...]
    screenshot: Screenshot


class VisualDiff(Contract):
    comparison_key: Id
    actual_sha256: Sha256
    expected_sha256: Sha256
    ratio: Ratio
    passed: Flag
    different: int | None = None
    allowed: int | None = None


class BrowserCriterion(Contract):
    id: Id
    result: Result
    note: str
    keys: tuple[Id, ...] = ()


class BrowserQa(Contract):
    baseline_digest: Sha256
    routes: tuple[BrowserRoute, ...]
    visual_diff: tuple[VisualDiff, ...]
    criteria: tuple[BrowserCriterion, ...]
    passed: Flag

    @model_validator(mode="after")
    def validate_passed(self) -> Self:
        if self.passed and (
            not self.routes
            or any(route.console_errors or route.request_errors or route.axe for route in self.routes)
            or any(not diff.passed for diff in self.visual_diff)
            or any(item.result in ("fail", "unverified") for item in self.criteria)
        ):
            raise ValueError("browser QA contradicts findings")
        return self


class Handoff(Contract):
    task_key: TaskKey
    changed_files: tuple[RepoPath, ...]
    decisions: tuple[Text, ...]
    open_questions: tuple[Text, ...]
    tests_added: tuple[Id, ...]


class VerifyCommand(Contract):
    cmd: Text
    exit_code: ExitCode | None
    duration_s: Duration | None
    output_tail: str


class VerifySuite(Contract):
    id: Id
    executed: Counter
    passed: Counter
    failed: Counter
    skipped: Counter
    test_ids: tuple[Id, ...]
    failed_ids: tuple[Id, ...] = Field(default=(), max_length=50, exclude_if=lambda value: not value)

    @model_validator(mode="after")
    def validate_counts(self) -> Self:
        if self.executed != self.passed + self.failed:
            raise ValueError("executed must equal passed plus failed")
        if len(self.failed_ids) > self.failed or not set(self.failed_ids).issubset(self.test_ids):
            raise ValueError("failed ids must belong to executed tests")
        return self


class VerifyLibraryFinding(Contract):
    rule: str
    path: str
    line: int
    new: bool


class VerifyLibraryCheck(Contract):
    id: str
    mode: Literal["advisory", "blocking"]
    state: Literal[
        "passed", "failed", "sample_only", "tool_missing", "tool_changed", "timeout", "oom", "report_invalid"
    ]
    findings: tuple[VerifyLibraryFinding, ...] = Field(max_length=50)
    omitted: int


class VerifyLibraryOmission(Contract):
    id: str
    reason: str


class Verify(Contract):
    scope: Scope
    snapshot_id: Id
    head_sha: GitSha | None = None
    commands: tuple[VerifyCommand, ...]
    suites: tuple[VerifySuite, ...]
    passed: Flag
    library: tuple[VerifyLibraryCheck, ...] = Field(default=(), exclude_if=lambda value: not value)
    library_omitted: tuple[VerifyLibraryOmission, ...] = Field(default=(), exclude_if=lambda value: not value)

    @model_validator(mode="after")
    def validate_passed(self) -> Self:
        if self.scope == Scope.REQUEST and self.head_sha is None:
            raise ValueError("request verify requires head_sha")
        if len({suite.id for suite in self.suites}) != len(self.suites):
            raise ValueError("duplicate suite id")
        if self.passed and (
            not self.commands
            or not any(suite.executed > 0 for suite in self.suites)
            or any(command.exit_code != 0 for command in self.commands)
            or any(suite.failed != 0 for suite in self.suites)
            or any(c.mode == "blocking" and c.state not in ("passed", "sample_only") for c in self.library)
        ):
            raise ValueError("verify contradicts command or suite results")
        return self


def validate_verify(verify: Verify, required_suites: Collection[str]) -> None:
    if verify.passed:
        executed = {suite.id for suite in verify.suites if suite.executed > 0}
        if not {s for s in required_suites if not s.startswith("library:")} <= executed:
            raise ArtifactError("required_suite_not_executed")


class SecurityFinding(Contract):
    tool: Id
    rule: Id
    file: RepoPath
    line: Revision
    severity: Literal["info", "low", "medium", "high", "critical"]
    status: Literal["open", "resolved", "false_positive", "accepted"]


class Security(Contract):
    findings: tuple[SecurityFinding, ...]
    llm_notes: str
    passed: Flag

    @model_validator(mode="after")
    def validate_passed(self) -> Self:
        if self.passed and any(
            finding.severity in ("high", "critical") and finding.status == "open" for finding in self.findings
        ):
            raise ValueError("security contradicts open high severity finding")
        return self


class MustFix(Contract):
    task_key: TaskKey
    file: RepoPath
    problem: Text
    fix: Text


class FollowUp(Contract):
    title: Text
    why: Text


class Review(Contract):
    verdict: Literal["approve", "changes"]
    must_fix: tuple[MustFix, ...]
    follow_up: tuple[FollowUp, ...]

    @model_validator(mode="after")
    def validate_verdict(self) -> Self:
        if (self.verdict == "changes") != bool(self.must_fix):
            raise ValueError("review verdict contradicts must_fix")
        return self


class CriterionEvidence(Contract):
    id: Id
    task_keys: tuple[TaskKey, ...]
    artifact_ids: tuple[Id, ...]
    result: Result


class Evidence(Contract):
    base_sha: GitSha
    head_sha: GitSha
    plan_digest: Sha256
    approval_carryover_id: Id | None = None
    design_digest: Sha256 | None = None
    config_digest: Sha256
    task_checkpoints: tuple[Id, ...]
    criteria: tuple[CriterionEvidence, ...]
    verify_id: Id
    browser_qa_id: Id | None = None
    security_id: Id
    review_id: Id
    digest: Sha256


class PullRequestRef(Contract):
    repo: Id
    branch: Id
    base_sha: GitSha
    head_sha: GitSha
    evidence_digest: Sha256
    url: Id
    number: Revision


class Lesson(Contract):
    text: Text
    scope: Literal["project", "global"]
    evidence: tuple[Text, ...]


class Proposal(Contract):
    target: Id
    change: Text
    role: Id | None = None
    item: Literal["prompt", "skills"] | None = None
    stage_id: Id | None = None
    action: Literal["add", "remove"] | None = None
    reason: Text | None = None
    evidence: tuple[Text, ...] = ()


class Lessons(Contract):
    lessons: tuple[Lesson, ...]
    proposals: tuple[Proposal, ...]


class SystemRef(Contract):
    kind: SystemKind
    record_id: Id
    project_id: Id
    request_id: Id
    stage_run_id: Id
    revision: Revision
    digest: Sha256


class SystemRecord(SystemRef):
    producer: Literal["api", "worker"]
    actor_id: Id
    authorized_actor_id: Id
    gate_run_id: Id | None
    active: Flag


def verify_system_ref(ref: SystemRef, record: SystemRecord | None, *, producer: str) -> None:
    owner = SYSTEM_OWNERS[ref.kind]
    if producer != owner or record is None:
        raise ArtifactError("system_record_untrusted")
    if (
        record.producer != owner
        or not record.active
        or record.actor_id != record.authorized_actor_id
        or any(getattr(ref, field) != getattr(record, field) for field in SystemRef.model_fields)
        or (ref.kind == "approval" and record.gate_run_id != ref.stage_run_id)
    ):
        raise ArtifactError("system_record_mismatch")


ARTIFACT_KINDS: dict[str, type[Contract]] = {
    "acceptance": Acceptance,
    "context_pack": ContextPack,
    "plan": Plan,
    "repro": Repro,
    "tokens": Tokens,
    "prototype": Prototype,
    "design_check": DesignCheck,
    "browser_qa": BrowserQa,
    "handoff": Handoff,
    "verify": Verify,
    "security": Security,
    "review": Review,
    "evidence": Evidence,
    "pr": PullRequestRef,
    "lessons": Lessons,
}


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ArtifactError("duplicate_json_key")
        result[key] = value
    return result


def _reject_constant(value: str) -> Any:
    raise ArtifactError("invalid_json_number")


def _finite_float(value: str) -> float:
    number = float(value)
    if number in (float("inf"), float("-inf")):
        raise ArtifactError("invalid_json_number")
    return number


def read_artifact_json(raw: bytes) -> Any:
    if len(raw) > MAX_ARTIFACT_BYTES:
        raise ArtifactError("artifact_too_large")
    try:
        return json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
            parse_float=_finite_float,
        )
    except ArtifactError:
        raise
    except UnicodeError:
        raise ArtifactError("invalid_utf8") from None
    except (ValueError, RecursionError):
        raise ArtifactError("invalid_artifact") from None


def parse_artifact(kind: str, raw: bytes) -> Contract:
    model = ARTIFACT_KINDS.get(kind)
    if model is None:
        raise ArtifactError("unknown_artifact_kind")
    data = read_artifact_json(raw)
    try:
        return model.model_validate(data)
    except (ValueError, RecursionError, ValidationError):
        raise ArtifactError("invalid_artifact") from None
