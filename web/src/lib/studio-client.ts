import type { SkillAddClient } from "./skill-add";
import type { SystemClient } from "./system";
import type { SkillsClient } from "./skills";
import type { ManagerClient } from "./manager-work";
import type { GitHubTokenClient as importGithubTokenClient } from "./github-token";
import type { LibraryClient } from "./library";
import type { AskManagerClient } from "./ask-manager";
import type {
  AgentActivationClient,
  AgentDraftsClient,
  AgentManagementClient,
  AgentSuggestionsClient,
} from "./agent-management";
import type { AccountsClient } from "./accounts";
import type { AssignmentsClient } from "./assignments";
import type { components } from "@/generated/api";
import type {
  RepositoryBinding,
  RepositoryOperation,
  RepositoryPermissions,
  RepositoryAction,
  ContextPack,
  Acceptance,
  Approval,
  ApprovalCarryover,
  ArtifactEnvelope,
  Attempt,
  BrowserQa,
  Budget,
  DesignCheck,
  DesignReview,
  IntakeFacts,
  SystemDesign,
  Evidence,
  GateKind,
  Handoff,
  Plan,
  Prototype,
  PullRequestRef,
  Request,
  RequestStatus,
  Review,
  Repro,
  Security,
  StageId,
  StageRun,
  StreamEvent,
  SystemRecord,
  Task,
  Tokens,
  UsageRecord,
  Verify,
} from "@/generated/contracts";
import type { RequestFlags, ResolvedStep, Workflow } from "./registry";
export type AuditPage = import("@/generated/api").components["schemas"]["AuditPage"];
export type GuardrailsView = import("@/generated/api").components["schemas"]["Guardrails"];
export type AuditQuery = { source?: string; requestId?: string; cursor?: string };
export type WriteKey = { projectId: string; idempotencyKey: string };
export type Versioned = WriteKey & { revision: number; etag: string };
/** Stable codes: translate at the screen boundary; never embed user data in errors. */
export const blockedReasons = [
  "documents_exist",
  "repository_base_unreadable",
  "empty_repository_use_feature",
  "outside_stack_choice_required",
  "stack_replacement_required",
  "library_import_unavailable",
  "new_library_required",
  "clone_required",
  "read_required",
  "repository_disabled",
  "project_unavailable",
  "waiting_on_gate",
  "comment_required",
  "reason_required",
  "blocking_findings",
  "evidence_missing",
  "evidence_stale",
  "verify_required",
  "review_required",
  "merge_protection_required",
  "browser_qa_required",
  "design_check_required",
  "design_threads_open",
  "design_target_invalid",
  "invalid_title",
  "unknown_workflow",
  "workflow_not_allowed",
  "missing_ui_task",
  "not_applicable",
  "approval_invalid",
  "base_changed",
  "stale_revision",
  "no_change",
  "manager_fixing",
  "retry_limit",
  "reconciliation_required",
  "budget_exhausted",
  "offline",
  "locks_unavailable",
  "stream_gap",
  "stale_snapshot",
  "invalid_idempotency_key",
  "capability_unavailable",
  "merge_off",
  "restore_not_rehearsed",
  "merge_in_progress",
  "close_in_progress",
  "invalid_comment",
  "invalid_cursor",
  "preview_disabled",
  "not_allowed",
  "source_missing",
  "preview_limit",
  "preview_closing",
  "snapshot_incompatible",
  "snapshot_missing",
  "snapshot_corrupt",
  "snapshot_invalid",
] as const;
export type BlockedReason = (typeof blockedReasons)[number];
export type CommandResult<T> =
  | { kind: "recorded"; value: T }
  | { kind: "pending"; statusUrl: string }
  | {
      kind: "conflict";
      code: string;
      project?: { projectId: string; projectName: string };
    }
  | { kind: "stale"; currentRevision: number }
  | { kind: "precondition_required"; reloadUrl: string }
  | { kind: "blocked"; reasons: BlockedReason[] };
export type DecisionInput = Versioned & {
  requestId: string;
  gateRunId: string;
  gate: GateKind;
  digest: string;
  decision: "approve" | "request_changes";
  comment?: string;
  revise?: "design" | "plan";
  outsideStackChoice?: "continue" | "change" | "wait";
  stackReplacement?: string;
};
export type DecisionResult = CommandResult<{ decisionId: string }>;
export type ControlResult = CommandResult<{ requestId: string; revision: number }>;
export type NewRequest = {
  title: string;
  description?: string;
  workflow: Workflow;
  touchesUi: boolean;
  touchesBackend?: boolean;
  hasApprovedBaseline?: boolean;
  draft?: boolean;
  designChoice?: "auto" | "always" | "skip";
};
export type VersionedView<T> = { data: T; revision: number; etag: string };
export type ArtifactData =
  | { kind: "intake_facts"; value: IntakeFacts }
  | { kind: "system_design"; value: SystemDesign }
  | { kind: "system_design_review"; value: DesignReview }
  | { kind: "context_pack"; value: ContextPack }
  | { kind: "plan"; value: Plan }
  | { kind: "acceptance"; value: Acceptance }
  | { kind: "verify"; value: Verify }
  | { kind: "browser_qa"; value: BrowserQa }
  | { kind: "design_check"; value: DesignCheck }
  | { kind: "tokens"; value: Tokens }
  | { kind: "prototype"; value: Prototype }
  | { kind: "security"; value: Security }
  | { kind: "review"; value: Review }
  | { kind: "evidence"; value: Evidence }
  | { kind: "pr"; value: PullRequestRef }
  | { kind: "repro"; value: Repro }
  | { kind: "handoff"; value: Handoff }
  | { kind: "text"; value: string };
export type ArtifactView = VersionedView<ArtifactEnvelope> & { content: ArtifactData };
export type PlanView = VersionedView<Plan> & {
  artifactId: string;
  createdAt: string;
  refinement?: {
    approvedVersion: number;
    approvedDigest: string;
    approvedPlan: Plan;
    pieces: { taskKey: string; splitFrom: string }[];
  } | null;
};
export type DesignView = {
  revision: number;
  etag: string;
  digest: string;
  artifactIds: string[];
  createdAt: string;
  feedback: string | null;
};
export type RequestView = VersionedView<Request> & {
  title: string;
  fixtureCurrentState?: { baseSha: string; write: [string, ...string[]]; existing: string[] };
  outsideStackChoice?: {
    digest: string;
    choice: "continue" | "change" | "wait";
    replacement: string | null;
    stacks: import("@/generated/contracts").DesignStack[];
    recreated_key?: string;
  } | null;
  canImportLibrary?: boolean;
  description: string | null;
  workflow: Workflow;
  flags: RequestFlags;
  createdAt: string;
  updatedAt: string;
  draft: boolean;
  currentStageId: StageId | null;
  cursor: number;
  steps: ResolvedStep[];
  plans: PlanView[];
  designFeedback: string | null;
  designReview: components["schemas"]["DesignReviewStateView"];
  designs: DesignView[];
  carryovers: VersionedView<ApprovalCarryover>[];
  headSha: string | null;
  baseSha: string | null;
  baseFetchedAt?: string | null;
  baseRefreshError?: string | null;
  previousStatus: RequestStatus | null;
  blockedReason?: string | null;
  waitingForBase?: boolean;
  quotaWait: {
    cli: "claude" | "codex";
    since: string | null;
    nextTryAt: string;
    resetAt: string | null;
  } | null;
  blockedFund: "global_day" | "project_day" | "request" | "task" | "stage" | null;
  fixtureLimitTokens?: number | null;
  fixtureLimitMinutes?: number | null;
  merge: { state: "waiting_github" | "merged"; receipt: SystemRecord | null; sha: string | null } | null;
};
export type TaskView = VersionedView<Task> & {
  title: string;
  tokenEstimate: { value: number; estimated: true };
  retryCount: number;
  retryCounts: { temporary: number; fix: number; scope: number };
  retryKind: "temporary" | "fix" | "scope";
  reconciled: boolean;
  reservedTokens: number | null;
  pendingTokens: number | null;
};
export type GateView = {
  projectId: string;
  requestId: string;
  gateRunId: string;
  gate: GateKind;
  revision: number;
  readonly targetRevision: number;
  enabledClis?: string[] | null;
  outsideStacks?: import("@/generated/contracts").DesignStack[];
  canImportLibrary?: boolean;
  etag: string;
  digest: string;
  openedAt: string;
  closedAt?: string;
  closedReason?: "request_cancelled" | "pr_closed" | "superseded";
  blockers: BlockedReason[];
  runtime?: import("@/generated/api").components["schemas"]["GateRuntime"] | null;
} & (
  | {
      state: "pending" | "closed";
      decisionId?: never;
      decision?: never;
      actor?: never;
      decidedAt?: never;
      comment?: never;
      approval?: never;
      active?: never;
    }
  | {
      state: "decided";
      decisionId: string;
      decision: DecisionInput["decision"];
      actor: string;
      decidedAt: string;
      comment: string | null;
      approval: Approval;
      active: boolean;
    }
);
export type AttemptView = VersionedView<Attempt> & {
  startedAt: string;
  endedAt: string | null;
  usage: UsageRecord[] | null;
  budget: Budget | null;
  inputArtifactIds: string[];
  outputArtifactIds: string[];
  checkpoint: SystemRecord | null;
  commands: {
    command: string;
    result: string | null;
    exitCode: number | null;
    durationSeconds: number | null;
    startedAt?: string;
  }[];
  reservedTokens: number | null;
  pendingTokens: number | null;
  switchRefused: string | null;
  accountLabel: string | null;
  route: { reason: string; skipped: { cli: string; accountLabel: string | null; code: string }[] } | null;
  fixtureSettledTokens?: number;
};
export type StudioSnapshot = {
  projectId: string;
  projectName: string;
  repositoryHasCode?: boolean | null;
  streamSeq: number;
  simulated?: boolean;
  notice?: "reset";
  requests: RequestView[];
  tasks: TaskView[];
  gates: GateView[];
  stageRuns: VersionedView<StageRun>[];
  attempts: AttemptView[];
  artifacts: ArtifactView[];
  events: StreamEvent[];
  managerDecisions: {
    revision: number;
    etag: string;
    code: string;
    at: string;
    requestId: string;
    source: "policy";
    cause: string;
    action: string;
    remainingRetries: number;
  }[];
  fleet: {
    revision: number;
    etag: string;
    role: string;
    executor: string;
    status: "running" | "idle";
    runs: number;
    passed: number;
    tokens: number | null;
  }[];
  commandLog: { revision: number; etag: string; operation: string; at: string; actor: string }[];
  diffs: {
    revision: number;
    etag: string;
    requestId: string;
    headSha: string;
    text: string;
    files: string[];
  }[];
  prChecks: {
    revision: number;
    etag: string;
    requestId: string;
    headSha: string;
    code: string;
    passed: boolean;
  }[];
  /** Knowledge versions waiting for the owner; not gates. */
  knowledgeWaiting?: { pending: number; approved: number } | null;
};
export type ServiceHealth = {
  worker: "ok" | "lost" | "never";
  servicePaused: boolean;
  lastSeenAt: string | null;
};
export type UsageGroup = "stage" | "task" | "request" | "model" | "day" | "cli" | "provider" | "project";
export type UsageSummary = import("@/generated/api").components["schemas"]["Summary"];
export type UsageCall = import("@/generated/api").components["schemas"]["Call"];
export type UsageCallPage = import("@/generated/api").components["schemas"]["CallPage"];
export type UsageBudget =
  import("@/generated/api").components["schemas"]["aegisflow__api__usage_views__Budget"];
export type DailyLimitView = import("@/generated/api").components["schemas"]["PolicyView"] & { etag: string };
export type DailyLimitWrite = Omit<WriteKey, "projectId"> & {
  projectId: string | null;
  etag: string;
  revision: number;
  dayTokens: number;
  alertPercent: number;
  reason: string;
};
export type PauseAllRequest = import("@/generated/api").components["schemas"]["PauseAllRequest"];
export type PauseAllPreview = import("@/generated/api").components["schemas"]["PauseAllPreview"];
export type PauseAllResult = {
  id: string;
  key: string;
  result: "paused" | "pausing" | "merge_in_progress" | "close_in_progress";
};
export type ManagerFixSetting = { enabled: boolean; perTask: number; perRequest: number };
type SettingData = string | number | boolean | null | ManagerFixSetting;
type SettingDetail = Omit<
  import("@/generated/api").components["schemas"]["SettingDetail"],
  "value" | "default"
> & { value: SettingData; default: SettingData };
export type SettingsView = Omit<
  import("@/generated/api").components["schemas"]["SettingsView"],
  "settingDetails"
> & { settingDetails?: Record<string, SettingDetail> | null };
export type SettingKey =
  | "execution"
  | "github"
  | "merge"
  | "bootstrap"
  | "timezone"
  | "language"
  | "dependencies"
  | "knowledge"
  | "previews"
  | "manager_fix"
  | "code_map_prompt"
  | "code_map_prompt_tokens";
export type SettingValue = SettingDetail & { revision: number; etag: string };
export type SettingWrite = {
  realExecutionConfirmed?: boolean;
  key: SettingKey;
  value?: string | number | ManagerFixSetting;
  revision: number;
  etag: string;
  idempotencyKey: string;
};
export type RuntimeView = import("@/generated/api").components["schemas"]["RuntimeView"];
export type StageRoute = RuntimeView["routes"][number];
export type RuntimeQuota = RuntimeView["quota"][number];
export type TestReportView = import("@/generated/api").components["schemas"]["TestReportView"];
export type DeliveryView = import("@/generated/api").components["schemas"]["DeliveryView"];
export type OpenedPreview = import("@/generated/api").components["schemas"]["OpenedPreview"];
export type PreviewView = import("@/generated/api").components["schemas"]["CurrentPreview"] & {
  etag: string | null;
};
export type DesignThreadView = import("@/generated/api").components["schemas"]["DesignThreadView"];
export type OpenDesignThreadInput = WriteKey & {
  requestId: string;
} & import("@/generated/api").components["schemas"]["OpenDesignThreadBody"];
export type CloseDesignThreadInput = Versioned & { requestId: string; threadId: string; reason: string };
export type Portfolio = import("@/generated/api").components["schemas"]["Portfolio"];
export type Dependencies = import("@/generated/api").components["schemas"]["Dependencies"];
export type FollowUps = import("@/generated/api").components["schemas"]["Listing"];
export type FollowUpDraft = import("@/generated/api").components["schemas"]["Created"];
export type Conflicts = import("@/generated/api").components["schemas"]["Conflicts"];
export type DependencyResult =
  | Exclude<CommandResult<{ requestId: string; revision: number }>, { kind: "blocked" }>
  | { kind: "blocked"; reasons: string[] };
export type DependencyWrite = WriteKey & {
  requestId: string;
  etag: string;
  seenRevision: number;
  needs: string[];
};
export type FollowUpWrite = WriteKey & { requestId: string; key: string; etag: string };
export type BootstrapInput = components["schemas"]["PreviewBody"];
export type BootstrapPreview = components["schemas"]["Preview"];
export type BootstrapTemplate = components["schemas"]["TemplateView"];
export type BootstrapDiff = components["schemas"]["Diff"];
export type BootstrapTargetInput = components["schemas"]["TargetBody"];
export type BootstrapTarget = components["schemas"]["TargetView"];
export type BootstrapAgreement = components["schemas"]["IntentBody"];
export type BootstrapIntent = components["schemas"]["IntentView"];
export type BootstrapScaffoldInput = Partial<components["schemas"]["ScaffoldBody"]>;

type Api = import("@/generated/api").components["schemas"];
export type EvaluationCase = Api["CaseView"];
export type EvaluationCaseDetail = Api["CaseDetail"];
export type EvaluationResultView = Api["ResultView"];
export type EvaluationMeasure = Api["Measure"];
export type EvaluationComparison = Api["ComparisonView"];
export type OfficeComparisonView = Api["OfficeView"];
export type ReleaseView = Api["ReleaseView"];
export type SubjectView = Api["SubjectView"];
export type EvaluationVersion = Api["VersionView"] & { etag: string };
export interface EvaluationClient {
  viewerKind(): Promise<"owner" | "manager">;
  evaluationCases(): Promise<EvaluationCase[]>;
  evaluationCase(id: string, version: string, cursor?: string): Promise<EvaluationCaseDetail>;
  evaluationComparison(left: string, right: string): Promise<EvaluationComparison>;
  officeComparison(): Promise<OfficeComparisonView>;
  releaseView(): Promise<ReleaseView>;
  evaluationVersion(cursor?: string): Promise<EvaluationVersion>;
}
export type KnowledgeItem = Api["SourceItem"];
export type KnowledgeList = Api["SourceList"];
export type KnowledgeSource = Api["SourceDetail"] & { etag: string };
export type KnowledgeVersion = Api["VersionDetail"] & { etag: string };
export type KnowledgeProposals = Api["ProposalList"];
export type KnowledgeQuery = {
  status?: string;
  kind?: string;
  stack?: string;
  waiting?: boolean;
  cursor?: string;
  limit?: number;
};
/** Phạm vi null là nguồn dùng chung. `revision`, `digest`, `etag` là đúng bản đang hiện trên màn hình. */
export type KnowledgeSeen = {
  scope: string | null;
  id: string;
  revision: number;
  digest: string;
  etag: string;
  idempotencyKey: string;
};
export type KnowledgeAction = KnowledgeSeen &
  (
    | { action: "draft"; title: string; tags: string[]; body: string }
    | { action: "submit" | "approve" | "share" }
    | { action: "publish"; sourceRevision: number; acceptUnmeasured: boolean }
    | { action: "revoke_version" | "revoke_source"; reason: "rights" | "outdated" }
  );
export type KnowledgeResult =
  | { kind: "recorded"; value: Record<string, unknown> }
  | { kind: "refused"; code: string }
  | { kind: "stale" }
  | { kind: "pending" };
export interface KnowledgeClient {
  knowledgeSources(scope: string | null, query?: KnowledgeQuery): Promise<KnowledgeList>;
  knowledgeSource(scope: string | null, sourceId: string): Promise<KnowledgeSource>;
  knowledgeVersion(scope: string | null, versionId: string): Promise<KnowledgeVersion>;
  knowledgeProposals(projectId: string, cursor?: string): Promise<KnowledgeProposals>;
  /** Mất phản hồi thì ném response_lost: gửi lại cùng khóa. */
  knowledgeCommand(input: KnowledgeAction): Promise<KnowledgeResult>;
}
export interface StudioClient
  extends
    ManagerClient,
    AskManagerClient,
    RepositoryClient,
    EvaluationClient,
    KnowledgeClient,
    LibraryClient,
    SkillsClient,
    SkillAddClient,
    SystemClient,
    AccountsClient,
    AssignmentsClient,
    AgentManagementClient,
    AgentDraftsClient,
    AgentActivationClient,
    AgentSuggestionsClient {
  designDiagram(
    projectId: string,
    artifactId: string,
    kind: "architecture" | "erd",
    language: "en" | "vi",
  ): Promise<string>;
  firstRun(): Promise<FirstRunView>;
  changeFirstRun(input: FirstRunWrite): Promise<FirstRunView>;
  bootstrapTarget(input: BootstrapTargetInput): Promise<BootstrapTarget>;
  createProject(
    input: components["schemas"]["CreateProjectBody"],
    key: string,
  ): Promise<{ projectId: string }>;
  agreeBootstrap(input: BootstrapAgreement, key: string): Promise<{ intentId: string }>;
  bootstrapIntent(id: string): Promise<BootstrapIntent>;
  /** Ba lệnh sau khi kho đã có. Từ chối thì ném Error(mã); mất phản hồi thì gửi lại cùng khóa. */
  bootstrapProject(
    intentId: string,
    input: components["schemas"]["BootstrapProjectBody"],
    key: string,
  ): Promise<{ projectId: string }>;
  bootstrapRepository(
    projectId: string,
    input: components["schemas"]["BootstrapRepositoryBody"],
    key: string,
  ): Promise<{ repositoryId: string }>;
  bootstrapScaffold(
    projectId: string,
    input: BootstrapScaffoldInput,
    key: string,
  ): Promise<{ requestId: string; key: string }>;
  bootstrapTemplates(): Promise<BootstrapTemplate[]>;
  bootstrapPreview(input: BootstrapInput): Promise<BootstrapPreview>;
  bootstrapCompare(left: BootstrapInput, right: BootstrapInput): Promise<BootstrapDiff>;
  portfolio(since: string): Promise<Portfolio>;
  dependencies(projectId: string, requestId: string): Promise<Dependencies>;
  replaceDependencies(input: DependencyWrite): Promise<DependencyResult>;
  followUps(projectId: string, requestId: string): Promise<FollowUps>;
  createFollowUp(input: FollowUpWrite): Promise<CommandResult<FollowUpDraft>>;
  conflicts(projectId: string, requestId: string): Promise<Conflicts>;
  designThreads(projectId: string, requestId: string): Promise<DesignThreadView[]>;
  openDesignThread(input: OpenDesignThreadInput): Promise<CommandResult<unknown>>;
  closeDesignThread(input: CloseDesignThreadInput): Promise<CommandResult<unknown>>;
  openPreview(input: WriteKey & { requestId: string }): Promise<CommandResult<OpenedPreview>>;
  currentPreview(projectId: string, requestId: string): Promise<PreviewView>;
  closePreview(
    input: WriteKey & { requestId: string; previewId: string; etag: string },
  ): Promise<CommandResult<unknown>>;
  testReport(projectId: string, requestId: string): Promise<TestReportView>;
  getDelivery(projectId: string, requestId: string): Promise<DeliveryView>;
  now?(): string;
  runtime(): Promise<RuntimeView>;
  runtimeProfile(
    profileId: string,
    enabled: boolean,
    input: { revision: number; etag: string; acceptTerms?: boolean; acceptExceptions?: string[] },
    key: string,
  ): Promise<void>;
  systemCertify(cli: "claude" | "codex", key: string): Promise<{ commandId: string }>;
  settings(): Promise<SettingsView>;
  bootstrapTokenStatus(): Promise<BootstrapTokenStatus>;
  saveBootstrapToken(input: { token: string; revision: number }, key: string, etag: string): Promise<void>;
  removeBootstrapToken(revision: number, key: string, etag: string): Promise<void>;
  passwordLogin(): Promise<{ required: boolean; revision: number; etag: string }>;
  changePasswordLogin(input: {
    required: boolean;
    password?: string;
    revision: number;
    etag: string;
    idempotencyKey: string;
  }): Promise<void>;
  /** Ngôn ngữ mặc định của bản cài, cho người chưa tự chọn. */
  defaultLanguage(): Promise<"en" | "vi" | null>;
  diagnostics(lang: "en" | "vi"): Promise<{ text: string; createdAt: string }>;
  setting(key: SettingKey): Promise<SettingValue>;
  /** `value` bỏ trống là về mặc định. */
  changeSetting(input: SettingWrite): Promise<CommandResult<{ revision: number }>>;
  agents(): Promise<AgentsRegistry>;
  context(projectId: string, runId: string): Promise<ContextTrace>;
  screenshotUrl(projectId: string, requestId: string, sha256: string): string | null;
  outputUrl(projectId: string, runId: string, number: number, sha256: string): string;
  audit(projectId: string | null, query: AuditQuery): Promise<AuditPage>;
  guardrails(projectId: string): Promise<GuardrailsView>;
  usageSummary(
    projectId: string,
    options: { by: UsageGroup; from?: string; to?: string },
  ): Promise<UsageSummary>;
  usageCalls(
    projectId: string,
    options: { by: UsageGroup; key: string; from?: string; to?: string; cursor?: string },
  ): Promise<UsageCallPage>;
  allUsageSummary(options: { by: UsageGroup; from?: string; to?: string }): Promise<UsageSummary>;
  budget(projectId: string, requestId?: string): Promise<UsageBudget>;
  dailyLimit(projectId: string | null, cursor?: string): Promise<DailyLimitView>;
  changeDailyLimit(input: DailyLimitWrite): Promise<CommandResult<{ revision: number }>>;
  pausePreview(projectId: string): Promise<PauseAllPreview>;
  pauseAll(input: WriteKey & { digest: string }): Promise<CommandResult<{ results: PauseAllResult[] }>>;
  raiseBudget(
    input: Versioned & { requestId: string; limitTokens?: number; limitMinutes?: number },
  ): Promise<CommandResult<{ requestId: string; revision: number }>>;
  reservations(
    projectId: string,
    status: "pending" | "held" | "settled",
    cursor?: string,
  ): Promise<import("@/generated/api").components["schemas"]["ReservationPage"]>;
  resolveReservation(
    input: WriteKey & { reservationId: string; actualTokens: number | null },
  ): Promise<CommandResult<unknown>>;
  serviceHealth(): Promise<ServiceHealth>;
  acknowledgeNotice?(): void;
  listProjects(): Promise<{ projectId: string; name: string }[]>;
  snapshot(projectId: string): Promise<StudioSnapshot>;
  subscribe(
    projectId: string,
    after: number,
    onChange: (s: StudioSnapshot) => void,
    onStale?: () => void,
  ): () => void;
  getCommandStatus(
    statusUrl: string,
  ): Promise<
    CommandResult<{ decisionId: string } | { requestId: string; revision: number } | { key: string }>
  >;
  recordCurrentState(input: WriteKey): Promise<CommandResult<{ key: string }>>;
  createRequest(input: NewRequest & WriteKey): Promise<CommandResult<{ key: string }>>;
  decide(input: DecisionInput): Promise<DecisionResult>;
  recreateWithLibrary(input: Versioned & { requestId: string }): Promise<CommandResult<{ key: string }>>;
  closePr(input: Omit<DecisionInput, "decision"> & { gate: "pr" }, reason: string): Promise<ControlResult>;
  control(
    input: Versioned & { requestId: string; action: "pause" | "resume" | "cancel" | "retry" },
  ): Promise<ControlResult>;
  retry(input: Versioned & { taskId: string }): Promise<ControlResult>;
  simulation?: {
    advance(input: Versioned & { requestId: string }): Promise<ControlResult>;
    reset(): Promise<void>;
  };
}

export type FirstRunView = import("@/generated/api").components["schemas"]["FirstRunView"];
export type FirstRunWrite = {
  revision: number;
  etag: string;
  idempotencyKey: string;
  mode?: "trial" | "real" | null;
  recoveryConfirmed?: boolean;
  skippedSteps?: number[];
  closed?: boolean;
};

export type BootstrapTokenStatus = components["schemas"]["Status"];
export function sameOriginStatusUrl(value: string, origin: string): string {
  const url = new URL(value, origin);
  if (url.origin !== new URL(origin).origin || url.username || url.password)
    throw new Error("foreign_status_url");
  return url.href;
}

export function pendingGates(snapshot: StudioSnapshot): GateView[] {
  return snapshot.gates.filter((gate) => gate.state === "pending" && !gate.closedAt);
}

export type NewRepository = { url: string; profileRef: string; defaultBranch?: string };
export type RepositoryBlockedReason =
  | "invalid_repository_url"
  | "profile_unavailable"
  | "invalid_branch"
  | "push_required"
  | "pr_required"
  | "active_requests"
  | "repository_busy"
  | "code_map_unavailable"
  | "owner_required";
export type RepositoryReason = BlockedReason | RepositoryBlockedReason;
export type RepositoryCommandResult<T> =
  | Exclude<CommandResult<T>, { kind: "blocked" }>
  | { kind: "blocked"; reasons: RepositoryReason[]; requestKeys?: string[] };
export type RepositoryResult = RepositoryCommandResult<{ repositoryId: string; operationId?: string }>;
export type RepositoryCheck = {
  url: string;
  profileRef: string;
  defaultBranch: string;
  permissions: RepositoryPermissions;
  checkedAt: string;
  source: string;
};
export type RepositoryView = {
  data: RepositoryBinding;
  etag: string;
  clonePath: string | null;
  contextStale: boolean;
  canWrite?: boolean;
  codeMap: {
    state: "ready" | "building" | "queued" | "failed" | "off" | "none";
    commit: string | null;
    age: number | null;
    builtAt?: string | null;
    behind?: boolean;
    codeFiles: number | null;
    filesLeftOut: number | null;
    errorCode: string | null;
  };
  activeRequestKeys: string[];
};
export type RepositoryOperationView = {
  data: RepositoryOperation;
  startedAt: string;
  finishedAt: string | null;
  retryEligible: boolean;
};
export interface RepositoryClient extends importGithubTokenClient {
  listRepositories(
    projectId: string,
    cursor?: string,
  ): Promise<{ items: RepositoryBinding[]; nextCursor?: string }>;
  getRepository(projectId: string, id: string): Promise<RepositoryBinding>;
  registerRepository(input: NewRepository & WriteKey): Promise<RepositoryResult>;
  repositoryCommand(
    input: Versioned & { repositoryId: string; action: RepositoryAction },
  ): Promise<RepositoryResult>;
  codeMapCommand(input: Versioned & { repositoryId: string; enabled?: boolean }): Promise<RepositoryResult>;
  getOperation(projectId: string, operationId: string): Promise<RepositoryOperation>;
  getRepositoryView(projectId: string, id: string): Promise<RepositoryView>;
  listRepositoryOperations(projectId: string, id: string): Promise<RepositoryOperationView[]>;
  listRepositoryProfiles(projectId: string): Promise<string[]>;
  checkRepositoryAccess(input: NewRepository & WriteKey): Promise<RepositoryCommandResult<RepositoryCheck>>;
  updateRepositoryProfile(
    input: Versioned & { repositoryId: string; profileRef?: string; defaultBranch?: string },
  ): Promise<RepositoryResult>;
}
export type AgentsRegistry = import("@/generated/api").components["schemas"]["AgentsView"];
export type AgentRegistryEntry = import("@/generated/api").components["schemas"]["AgentView"];
export type ContextTrace = import("@/generated/api").components["schemas"]["ContextTraceView"];
export type ContextAttempt = import("@/generated/api").components["schemas"]["ContextAttemptView"];
