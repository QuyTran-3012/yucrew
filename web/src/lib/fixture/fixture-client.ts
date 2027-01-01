import { currentStateRequest, currentStateTargets } from "./current-state";
import { fixtureDiagram } from "./design-diagrams";
import { outsideStackDemo } from "./outside-stack-demo";
import { fixtureImpact } from "./impact-samples";
import { skillAddFixture } from "./skill-add";
import { systemFixture } from "./system";
import { skillsFixture } from "./skills";
import { managerFixture } from "./manager";
import { libraryTrace, libraryVerify } from "./library-run-data";
import { askManagerFixture } from "./ask-manager";
import { agentSuggestionsFixture } from "./agent-suggestions";
import { agentDraftsFixture } from "./agent-drafts";
import { agentManagementFixture } from "./agent-management";
import { accountsFixture } from "./accounts";
import { assignmentsFixture } from "./assignments";
import { fixtureConflicts } from "./portfolio-conflicts";
import { runtimeFixtureSchema } from "./runtime-validation";
import { newestCheck, objectsAt, place } from "./design-threads";
import { screenshots } from "./content/checks";
import { evaluationFixture } from "./evaluations";
import { knowledgeFixture } from "./knowledge";
import { libraryFixture, currentFixtureReleases } from "./library";
import { bootstrapFixture } from "./bootstrap";
import { bootstrapLinkFixture } from "./bootstrap-link";
import { registry } from "../registry";
import { fixtureSummary, fixtureAllSummary, fixtureBudget } from "./usage";
import { createRepositoryClient } from "./repository-client";
import { repositorySeed } from "./repository-seed";
import { sameOriginStatusUrl } from "../studio-client";
import { canonical, digest as makeDigest, etag } from "./state";
import type {
  StudioClient,
  StudioSnapshot,
  CommandResult,
  PauseAllPreview,
  PauseAllResult,
  SettingKey,
} from "../studio-client";
import { reduce, type Action } from "./reducer";
import { load, save, STORAGE_KEY, type Storage } from "./storage";
import { publicSnapshot, type AnyResult } from "./state";
import { projects } from "./dataset";
import { deliveryFixtures } from "./delivery-fixtures";
const sampleOutputDigest = "cd31987bebd1e7886b729880e7899b419ea31acc38bc3bbd1ac49e401eff27c1";
// Trích từ config/skills.yaml, một kỹ năng chưa cài để thấy lý do.
const sampleSkills = [
  {
    id: "api-design-principles",
    summary: "API design principles",
    available: true,
    reason: null,
    stages: ["plan"],
  },
  {
    id: "supabase-postgres-best-practices",
    summary: "Postgres best practices",
    available: true,
    reason: null,
    stages: ["plan", "implement", "review"],
  },
  {
    id: "vercel-react-best-practices",
    summary: "React and Next.js best practices",
    available: false,
    reason: "not_found",
    stages: ["ui_prototype", "implement", "review"],
  },
];
export type Scenario =
  "outside-stack" | "loading" | "empty" | "error" | "offline" | "stale" | "pending" | "lost-response";
export type Lock = { request<T>(name: string, callback: () => Promise<T>): Promise<T> };
export type FixtureOptions = {
  origin?: string;
  storage: Storage;
  locks: Lock | null;
  clock(): string;
  id(): string;
  online(): boolean;
  readableProjects?: readonly string[];
  libraryOwner?: boolean;
  libraryUnavailable?: boolean;
  agentVersionState?: import("../studio-client").Portfolio["agentVersionState"];
  scenario?: Scenario;
  onStorage(listener: (key: string | null) => void): () => void;
  fault?: { drop?: boolean; pending?: boolean };
  notice?: { pending(): boolean; set(): void; clear(): void };
};
type Subscription = { after: number; onChange(s: StudioSnapshot): void; onStale?: () => void };
type PauseCommands = Map<string, { body: string; result: CommandResult<{ results: PauseAllResult[] }> }>;
type PortfolioFixture = {
  dependencies: Map<string, { revision: number; needs: string[] }>;
  drafts: Map<string, import("../studio-client").FollowUpDraft>;
  pendingDrafts: Map<string, Promise<CommandResult<import("../studio-client").FollowUpDraft>>>;
  dependencyCommands: Map<string, { body: string; result: import("../studio-client").DependencyResult }>;
};
const portfolioStores = new WeakMap<Storage, PortfolioFixture>();
const pauseCommandStores = new WeakMap<Storage, PauseCommands>();
export function createFixtureClient(options: FixtureOptions): StudioClient {
  const agents = agentManagementFixture(
    () => projects.filter((p) => authorized(p.projectId)).map((p) => read(p.projectId)),
    options.clock,
    options.agentVersionState ?? "ok",
  );
  const drafts = agentDraftsFixture(agents.agentRegistry, agents.setRegistry, () =>
    currentFixtureReleases(options.storage),
  );
  const previewStorageKey = "aegisflow-fixture-previews";
  function getPreview(key: string): import("../studio-client").PreviewView | undefined {
    try {
      return JSON.parse(options.storage.getItem(previewStorageKey) ?? "{}")[key];
    } catch {
      return undefined;
    }
  }
  function setPreview(key: string, value: import("../studio-client").PreviewView) {
    let entries: Record<string, import("../studio-client").PreviewView> = {};
    try {
      entries = JSON.parse(options.storage.getItem(previewStorageKey) ?? "{}");
    } catch {
      /* Dữ liệu mẫu lỗi được thay mới. */
    }
    entries[key] = value;
    options.storage.setItem(previewStorageKey, JSON.stringify(entries));
  }
  const previewIntentKey = "aegisflow-fixture-preview-intents";
  function hasPreviewIntent(key: string) {
    try {
      return (JSON.parse(options.storage.getItem(previewIntentKey) ?? "[]") as string[]).includes(key);
    } catch {
      return false;
    }
  }
  function rememberPreviewIntent(key: string) {
    let values: string[] = [];
    try {
      values = JSON.parse(options.storage.getItem(previewIntentKey) ?? "[]");
    } catch {
      /* Dữ liệu mẫu lỗi được thay mới. */
    }
    options.storage.setItem(previewIntentKey, JSON.stringify([...values, key]));
  }
  const allowed = options.readableProjects ?? projects.map((p) => p.projectId);
  const subscriptions = new Map<string, Set<Subscription>>();
  const gaps = new Set<string>();
  const resetNotices = new Map<string, number>();
  let detach: (() => void) | null = null;
  const pending = new Map<string, { action: Action; looks: number; result?: AnyResult }>();
  const settingValues = new Map<
    SettingKey,
    string | number | import("@/lib/studio-client").ManagerFixSetting
  >();
  const settingRevisions = new Map<SettingKey, number>();
  const settingChanges = new Map<
    SettingKey,
    { who: string; when: string; fromValue: string; toValue: string; revision: number }[]
  >();
  const settingDefaults: Record<
    SettingKey,
    string | number | import("@/lib/studio-client").ManagerFixSetting | null
  > = {
    execution: "simulated",
    github: "simulated",
    merge: "off",
    bootstrap: "off",
    timezone: "UTC",
    language: null,
    dependencies: "off",
    knowledge: "off",
    previews: "off",
    code_map_prompt: "off",
    code_map_prompt_tokens: 1500,
    manager_fix: { enabled: true, perTask: 3, perRequest: 10 },
  };
  const settingDetail = (key: SettingKey) => ({
    value: settingValues.get(key) ?? settingDefaults[key],
    source: settingValues.has(key) ? ("owner" as const) : ("default" as const),
    changeable: key !== "previews",
    reason: key === "previews" ? "not_configured" : null,
    default: settingDefaults[key],
    ...(["execution", "github", "dependencies", "bootstrap", "merge"].includes(key)
      ? {
          requirements:
            key === "execution"
              ? [
                  { code: "cli_not_ready", met: true },
                  { code: "account_not_usable", met: true },
                ]
              : key === "github"
                ? [{ code: "repository_token_missing", met: false }]
                : key === "bootstrap"
                  ? [
                      { code: "bootstrap_requires_real_github", met: settingValues.get("github") === "real" },
                      { code: "creation_token_missing", met: false },
                    ]
                  : key === "merge"
                    ? [
                        { code: "merge_requires_real_github", met: settingValues.get("github") === "real" },
                        { code: "restore_not_rehearsed", met: false },
                      ]
                    : [],
          applied: (["api", "worker", "preview"] as const).map((service) => ({
            service,
            revision: 0,
            when: "2026-12-31T08:00:00Z",
            current: true,
          })),
          changes: settingChanges.get(key) ?? [],
        }
      : {}),
  });
  const settingCommands = new Map<string, import("../studio-client").CommandResult<{ revision: number }>>();
  const dailyPolicies = new Map<
    string,
    {
      dayTokens: number;
      alertPercent: number;
      revision: number;
      history: import("../studio-client").DailyLimitView["history"];
    }
  >();
  const dailyCommands = new Map<
    string,
    { body: string; result: import("../studio-client").CommandResult<{ revision: number }> }
  >();
  let pauseCommands = pauseCommandStores.get(options.storage);
  if (!pauseCommands) {
    pauseCommands = new Map();
    pauseCommandStores.set(options.storage, pauseCommands);
  }
  let scenarioDrop = options.scenario === "lost-response";
  const authorized = (id: string) => allowed.includes(id) && projects.some((p) => p.projectId === id);
  const deny = () => ({ kind: "blocked" as const, reasons: ["project_unavailable" as const] });
  function read(projectId: string): StudioSnapshot {
    if (!authorized(projectId)) throw new Error("project_unavailable");
    if (options.scenario === "error") throw new Error("fixture_error");
    const loaded = load(options.storage);
    if (loaded.reset) options.notice?.set();
    if (loaded.reset || options.notice?.pending()) {
      for (const project of loaded.data.projects) {
        resetNotices.set(project.projectId, project.streamSeq);
        delete project.notice;
      }
      if (loaded.reset) save(options.storage, loaded.data);
    }
    const state = loaded.data.projects.find((p) => p.projectId === projectId);
    if (!state) throw new Error("project_unavailable");
    if (options.scenario === "outside-stack") outsideStackDemo(state);
    const snapshot = publicSnapshot(state);
    const sampleRequest = snapshot.requests.find((request) => request.data.key === "REQ-072");
    const verifyArtifact = snapshot.artifacts.find(
      (artifact) =>
        artifact.content.kind === "verify" && artifact.data.request_id === sampleRequest?.data.request_id,
    );
    if (verifyArtifact?.content.kind === "verify") {
      Object.assign(verifyArtifact.content.value, structuredClone(libraryVerify));
      verifyArtifact.data.sha256 = makeDigest(verifyArtifact.content.value);
    }

    if (resetNotices.get(projectId) === snapshot.streamSeq) snapshot.notice = "reset";
    else resetNotices.delete(projectId);
    if (options.scenario === "empty")
      return {
        ...snapshot,
        requests: [],
        tasks: [],
        gates: [],
        stageRuns: [],
        attempts: [],
        artifacts: [],
        events: [],
        managerDecisions: [],
        fleet: [],
        commandLog: [],
        diffs: [],
        prChecks: [],
      };
    return snapshot;
  }
  function pausePreview(projectId: string, snapshot = read(projectId)): PauseAllPreview {
    const requests: PauseAllPreview["requests"] = [];
    const inProgress: PauseAllPreview["inProgress"] = [];
    for (const request of snapshot.requests) {
      if (request.draft || ["merged", "cancelled", "failed", "paused"].includes(request.data.status))
        continue;
      const runIds = new Set(
        snapshot.stageRuns
          .filter((run) => run.data.request_id === request.data.request_id)
          .map((run) => run.data.stage_run_id),
      );
      const running = snapshot.attempts.some(
        (attempt) => runIds.has(attempt.data.stage_run_id) && attempt.endedAt === null,
      );
      const item = {
        id: request.data.request_id,
        key: request.data.key,
        title: request.title,
        status: request.data.status,
        revision: request.revision,
        running,
      };
      if (request.merge?.state === "waiting_github")
        inProgress.push({ ...item, reason: "merge_in_progress" });
      else requests.push(item);
    }
    return {
      requests,
      inProgress,
      digest: makeDigest({
        projectId,
        requests: requests.map((item) => [item.id, item.revision]),
        inProgress: inProgress.map((item) => [item.id, item.revision]),
      }),
    };
  }
  function notify(projectId: string) {
    const subs = subscriptions.get(projectId);
    if (!subs?.size) return;
    let snapshot: StudioSnapshot;
    try {
      snapshot = read(projectId);
    } catch {
      return;
    }
    for (const sub of subs) {
      if (snapshot.streamSeq <= sub.after) continue;
      if (snapshot.streamSeq > sub.after + 1) {
        gaps.add(projectId);
        try {
          sub.onStale?.();
        } catch {
          /* Một subscriber lỗi không làm gián đoạn subscriber khác. */
        }
      }
      sub.after = snapshot.streamSeq;
      try {
        sub.onChange(structuredClone(snapshot));
      } catch {
        /* A subscriber cannot undo a committed write. */
      }
    }
  }
  async function write(action: Action, completing = false): Promise<AnyResult> {
    if (!authorized(action.input.projectId)) return deny();
    if (
      action.operation === "create" &&
      action.recordCurrentState &&
      !/^[A-Za-z0-9_-]{1,100}$/.test(action.input.idempotencyKey)
    )
      return { kind: "blocked", reasons: ["invalid_idempotency_key"] };
    if (!options.online() || options.scenario === "offline") return { kind: "blocked", reasons: ["offline"] };
    if (!options.locks) return { kind: "blocked", reasons: ["locks_unavailable"] };
    if (gaps.has(action.input.projectId)) return { kind: "blocked", reasons: ["stream_gap"] };
    if (options.scenario === "stale") return { kind: "blocked", reasons: ["stale_snapshot"] };
    return options.locks.request(STORAGE_KEY, async () => {
      // Conditions can change while this tab waits for another writer.
      if (!options.online() || options.scenario === "offline")
        return { kind: "blocked", reasons: ["offline"] };
      if (gaps.has(action.input.projectId)) return { kind: "blocked", reasons: ["stream_gap"] };
      const { data } = load(options.storage);
      const index = data.projects.findIndex((p) => p.projectId === action.input.projectId);
      if (index < 0) return deny();
      const before = data.projects[index];
      if (options.scenario === "outside-stack") outsideStackDemo(before);
      if (!completing) {
        const existing = [...pending.entries()].find(
          ([, p]) =>
            p.action.operation === action.operation &&
            p.action.input.projectId === action.input.projectId &&
            p.action.input.idempotencyKey === action.input.idempotencyKey,
        );
        if (existing)
          return canonical({
            input: existing[1].action.input,
            currentState:
              existing[1].action.operation === "create" && !!existing[1].action.recordCurrentState,
            reason: existing[1].action.operation === "close-pr" ? existing[1].action.reason : null,
          }) ===
            canonical({
              input: action.input,
              currentState: action.operation === "create" && !!action.recordCurrentState,
              reason: action.operation === "close-pr" ? action.reason : null,
            })
            ? (existing[1].result ?? { kind: "pending", statusUrl: existing[0] })
            : { kind: "conflict", code: "idempotency_conflict" };
      }
      if (
        action.operation === "create" &&
        !before.receipts.some((r) => r.operation === "create" && r.key === action.input.idempotencyKey)
      ) {
        const repository = data.repositories.repositories.find(
          (r) => r.data.project_id === action.input.projectId,
        );
        if (repository && ["disabled", "archived"].includes(repository.data.status))
          return { kind: "blocked", reasons: ["repository_disabled"] };
        if (!action.input.draft && (!repository?.clonePath || repository.data.status === "clone_failed"))
          return { kind: "blocked", reasons: ["clone_required"] };
        if (!action.input.draft && repository?.data.permissions.can_read !== true)
          return { kind: "blocked", reasons: ["read_required"] };
        if (action.recordCurrentState) {
          if (before.repositoryHasCode === false)
            return { kind: "blocked", reasons: ["empty_repository_use_feature"] };
          if (repository?.data.status !== "ready" || !repository.data.remote_sha)
            return { kind: "blocked", reasons: ["repository_base_unreadable"] };
          const paths = data.repositories.currentStatePaths?.[repository.data.repository_id];
          if (!paths) return { kind: "blocked", reasons: ["repository_base_unreadable"] };
          const targets = currentStateTargets(paths);
          if (!targets.write.length) return { kind: "blocked", reasons: ["documents_exist"] };
          action.currentState = {
            baseSha: repository.data.remote_sha,
            existing: targets.existing,
            write: [targets.write[0], ...targets.write.slice(1)],
          };
        }
      }
      const reduced = reduce(before, action);
      if (
        !completing &&
        action.operation !== "open-design-thread" &&
        action.operation !== "close-design-thread" &&
        (options.fault?.pending || options.scenario === "pending") &&
        reduced.result.kind === "recorded" &&
        reduced.next.streamSeq !== before.streamSeq
      ) {
        const statusUrl = `/fixture/commands/${encodeURIComponent(action.id)}`;
        pending.set(statusUrl, { action, looks: 0 });
        if (options.fault) options.fault.pending = false;
        return { kind: "pending", statusUrl };
      }
      if (reduced.result.kind === "recorded" && reduced.next.streamSeq !== before.streamSeq) {
        data.projects[index] = reduced.next;
        save(options.storage, data);
        notify(action.input.projectId);
        if (options.fault?.drop || scenarioDrop) {
          if (options.fault) options.fault.drop = false;
          scenarioDrop = false;
          throw new Error("response_lost");
        }
      }
      return reduced.result;
    });
  }
  const meta = () => ({ at: options.clock(), id: options.id(), actor: "owner" });
  function typed<T>(result: AnyResult, guard: (v: unknown) => v is T): CommandResult<T> {
    if (result.kind !== "recorded") return result;
    if (!guard(result.value)) throw new Error("invalid_command_result");
    return { kind: "recorded", value: result.value };
  }
  const isKey = (v: unknown): v is { key: string } =>
    !!v && typeof v === "object" && "key" in v && typeof v.key === "string";
  const isDecision = (v: unknown): v is { decisionId: string } =>
    !!v && typeof v === "object" && "decisionId" in v && typeof v.decisionId === "string";
  const isControl = (v: unknown): v is { requestId: string; revision: number } =>
    !!v &&
    typeof v === "object" &&
    "requestId" in v &&
    typeof v.requestId === "string" &&
    "revision" in v &&
    typeof v.revision === "number";
  let portfolio = portfolioStores.get(options.storage);
  if (!portfolio) {
    portfolio = {
      dependencies: new Map(),
      drafts: new Map(),
      pendingDrafts: new Map(),
      dependencyCommands: new Map(),
    };
    portfolioStores.set(options.storage, portfolio);
  }
  const {
    dependencies: dependencyState,
    drafts: followDrafts,
    pendingDrafts,
    dependencyCommands,
  } = portfolio;
  function requestRow(projectId: string, requestId: string) {
    const row = read(projectId).requests.find((item) => item.data.request_id === requestId);
    if (!row) throw new Error("project_unavailable");
    return row;
  }
  function dependencies(projectId: string, requestId: string): import("../studio-client").Dependencies {
    const snapshot = read(projectId);
    const current = requestRow(projectId, requestId);
    const state = dependencyState.get(`${projectId}:${requestId}`);
    const entry = (row: typeof current) => ({
      id: row.data.request_id,
      key: row.data.key,
      title: row.title,
      status: row.data.status,
    });
    return {
      revision: current.revision,
      editable:
        (current.baseSha === null || current.draft) &&
        !snapshot.stageRuns.some((run) => run.data.request_id === requestId),
      needs: snapshot.requests
        .filter((row) => state?.needs.includes(row.data.request_id))
        .map((row) => ({ ...entry(row), satisfied: row.data.status === "merged" })),
      neededBy: snapshot.requests
        .filter((row) =>
          dependencyState.get(`${projectId}:${row.data.request_id}`)?.needs.includes(requestId),
        )
        .map(entry),
    };
  }
  const knowledge = knowledgeFixture(options);
  const askClient = askManagerFixture(
    drafts.createDraft,
    undefined,
    undefined,
    agents.agentRegistry,
    new Map(projects.map((project) => [project.projectId, project.projectName])),
  );
  let passwordLoginRequired = true;
  let passwordLoginRevision = 0;
  const client: Omit<StudioClient, "bootstrapProject" | "bootstrapRepository" | "bootstrapScaffold"> = {
    async designDiagram(projectId, artifactId, kind, language) {
      const artifact = read(projectId).artifacts.find((item) => item.data.id === artifactId);
      if (artifact?.content.kind !== "system_design") throw new Error("not_found");
      return fixtureDiagram(artifact.content.value, kind, language);
    },
    async firstRun() {
      const key = "aegisflow-fixture-first-run";
      let saved: {
        mode: "trial" | "real" | null;
        recoveryConfirmed: boolean;
        skippedSteps: number[];
        closed: boolean;
        revision: number;
      } = {
        mode: null,
        recoveryConfirmed: false,
        skippedSteps: [],
        closed: false,
        revision: 0,
      };
      try {
        saved = { ...saved, ...JSON.parse(options.storage.getItem(key) ?? "{}") };
      } catch {
        /* A damaged fixture row starts from the sample defaults. */
      }
      const reasons = [
        saved.recoveryConfirmed ? null : "recovery_not_confirmed",
        null,
        saved.mode ? (saved.mode === "real" ? "real_execution_off" : null) : "run_mode_not_chosen",
        saved.mode === "trial" ? "trial_mode" : "no_enabled_cli",
        saved.mode === "trial" ? "trial_mode" : "repository_not_connected",
        "first_request_not_sent",
      ];
      let current = true;
      const steps = ["recovery_file", "machine", "run_mode", "coding_cli", "repository", "first_request"].map(
        (id, index) => {
          const reason = reasons[index];
          const state =
            reason === null
              ? "done"
              : saved.mode === "trial" && (index === 3 || index === 4)
                ? "skipped"
                : saved.skippedSteps.includes(index + 1)
                  ? "skipped"
                  : current
                    ? "current"
                    : "waiting";
          if (state === "current") current = false;
          return {
            id,
            state,
            reason: state === "skipped" && saved.skippedSteps.includes(index + 1) ? "left_for_later" : reason,
          };
        },
      );
      return {
        mode: saved.mode,
        recoveryConfirmed: saved.recoveryConfirmed,
        recoveryReminder: !saved.recoveryConfirmed,
        skippedSteps: saved.skippedSteps,
        closed: saved.closed,
        dailyTokenLimit: 2_000_000,
        revision: saved.revision,
        etag: `\"first-run-${saved.revision}\"`,
        steps,
      } as import("../studio-client").FirstRunView;
    },
    async changeFirstRun(input) {
      if (!options.online() || options.scenario === "offline") throw new Error("offline");
      const key = "aegisflow-fixture-first-run";
      let saved = {
        mode: null as "trial" | "real" | null,
        recoveryConfirmed: false,
        skippedSteps: [] as number[],
        closed: false,
        revision: 0,
      };
      try {
        saved = { ...saved, ...JSON.parse(options.storage.getItem(key) ?? "{}") };
      } catch {
        /* reset sample row */
      }
      if (input.revision !== saved.revision || input.etag !== `\"first-run-${saved.revision}\"`)
        throw new Error("stale_revision");
      saved = {
        ...saved,
        mode: input.mode === undefined ? saved.mode : input.mode,
        recoveryConfirmed: input.recoveryConfirmed ?? saved.recoveryConfirmed,
        skippedSteps: input.skippedSteps ?? saved.skippedSteps,
        closed: input.closed ?? saved.closed,
        revision: saved.revision + 1,
      };
      options.storage.setItem(key, JSON.stringify(saved));
      return this.firstRun();
    },
    async dependencies(projectId, requestId) {
      return dependencies(projectId, requestId);
    },
    async replaceDependencies(input) {
      if (!options.online() || options.scenario === "offline")
        return { kind: "blocked", reasons: ["offline"] };
      if (!options.locks) return { kind: "blocked", reasons: ["locks_unavailable"] };
      if (gaps.has(input.projectId)) return { kind: "blocked", reasons: ["stream_gap"] };
      if (options.scenario === "stale") return { kind: "blocked", reasons: ["stale_snapshot"] };
      if (!authorized(input.projectId)) return deny();
      return options.locks.request(`dependencies:${input.projectId}`, async () => {
        const commandKey = `${input.projectId}:${input.idempotencyKey}`;
        const body = canonical(input);
        const previous = dependencyCommands.get(commandKey);
        if (previous)
          return previous.body === body
            ? previous.result
            : { kind: "conflict", code: "idempotency_conflict" };
        const current = dependencies(input.projectId, input.requestId);
        if (
          current.revision !== input.seenRevision ||
          requestRow(input.projectId, input.requestId).etag !== input.etag
        )
          return { kind: "stale", currentRevision: current.revision };
        if (!current.editable) return { kind: "blocked", reasons: ["dependency_locked"] };
        const rows = read(input.projectId).requests;
        const reason =
          input.needs.length > 20
            ? "dependency_limit"
            : input.needs.includes(input.requestId)
              ? "dependency_self"
              : input.needs.some((id) => !rows.some((r) => r.data.request_id === id))
                ? "dependency_unknown"
                : input.needs.some(
                      (id) => rows.find((r) => r.data.request_id === id)?.data.status === "cancelled",
                    )
                  ? "dependency_closed"
                  : null;
        if (reason) return { kind: "blocked", reasons: [reason] };
        const visited = new Set<string>();
        const reaches = (id: string): boolean => {
          if (id === input.requestId) return true;
          if (visited.has(id)) return false;
          visited.add(id);
          return (dependencyState.get(`${input.projectId}:${id}`)?.needs ?? []).some(reaches);
        };
        if (input.needs.some(reaches)) return { kind: "blocked", reasons: ["dependency_cycle"] };
        const same =
          [...new Set(input.needs)].sort().join("\0") ===
          current.needs
            .map((item) => item.id)
            .sort()
            .join("\0");
        if (same) {
          const result = {
            kind: "recorded" as const,
            value: { requestId: input.requestId, revision: current.revision },
          };
          dependencyCommands.set(commandKey, { body, result });
          return result;
        }
        const revision = current.revision + 1;
        dependencyState.set(`${input.projectId}:${input.requestId}`, {
          revision,
          needs: [...new Set(input.needs)],
        });
        const loaded = load(options.storage);
        const row = loaded.data.projects
          .find((p) => p.projectId === input.projectId)
          ?.requests.find((r) => r.data.request_id === input.requestId);
        if (row) {
          row.revision = revision;
          row.data.revision = revision;
          row.etag = etag(row.etag, revision);
          save(options.storage, loaded.data);
        }
        const result = { kind: "recorded" as const, value: { requestId: input.requestId, revision } };
        dependencyCommands.set(commandKey, { body, result });
        return result;
      });
    },
    async followUps(projectId, requestId) {
      requestRow(projectId, requestId);
      const artifact = read(projectId).artifacts.findLast(
        (item) => item.data.request_id === requestId && item.content.kind === "review",
      );
      if (!artifact || artifact.content.kind !== "review") return { items: [] };
      const seen = new Set<string>();
      return {
        items: artifact.content.value.follow_up.flatMap((remark) => {
          const key = makeDigest(remark);
          if (seen.has(key)) return [];
          seen.add(key);
          return [
            {
              key,
              title: remark.title,
              why: remark.why,
              reviewArtifactId: artifact.data.id,
              created: (() => {
                const draft = followDrafts.get(`${projectId}:${requestId}:${key}`);
                const row =
                  draft && read(projectId).requests.find((request) => request.data.request_id === draft.id);
                return row
                  ? { id: row.data.request_id, key: row.data.key, status: row.data.status, draft: row.draft }
                  : null;
              })(),
            },
          ];
        }),
      };
    },
    async createFollowUp(input) {
      if (!authorized(input.projectId)) return deny();
      if (!options.online() || options.scenario === "offline")
        return { kind: "blocked", reasons: ["offline"] };
      if (!options.locks) return { kind: "blocked", reasons: ["locks_unavailable"] };
      if (gaps.has(input.projectId)) return { kind: "blocked", reasons: ["stream_gap"] };
      if (options.scenario === "stale") return { kind: "blocked", reasons: ["stale_snapshot"] };
      const source = requestRow(input.projectId, input.requestId);
      const token = `${input.projectId}:${input.requestId}:${input.key}`;
      if (input.etag !== source.etag) return { kind: "stale", currentRevision: source.revision };
      const existing = followDrafts.get(token);
      if (existing) return { kind: "recorded", value: existing };
      const pending = pendingDrafts.get(token);
      if (pending) return pending;
      const task: Promise<CommandResult<import("../studio-client").FollowUpDraft>> = (async () => {
        const item = (await client.followUps(input.projectId, input.requestId)).items.find(
          (r) => r.key === input.key,
        );
        if (!item) return deny();
        const result = await client.createRequest({
          projectId: input.projectId,
          idempotencyKey: input.idempotencyKey,
          title: item.title,
          description: item.why,
          workflow: source.workflow,
          touchesUi: source.flags.touches_ui,
          touchesBackend: source.flags.touches_backend,
          draft: true,
        });
        if (result.kind !== "recorded") return result;
        const row = read(input.projectId).requests.find((r) => r.data.key === result.value.key);
        if (!row) return deny();
        const draft = {
          id: row.data.request_id,
          key: row.data.key,
          status: row.data.status,
          draft: row.draft,
        };
        followDrafts.set(token, draft);
        return { kind: "recorded", value: draft };
      })();
      pendingDrafts.set(token, task);
      try {
        return await task;
      } finally {
        pendingDrafts.delete(token);
      }
    },
    async conflicts(projectId, requestId) {
      return fixtureConflicts(read(projectId), requestId, dependencyState);
    },
    async currentPreview(projectId, requestId) {
      const snapshot = read(projectId);
      const item = snapshot.requests.find((r) => r.data.request_id === requestId);
      if (!item) throw new Error("project_unavailable");
      const key = `${projectId}:${requestId}`;
      const view = getPreview(key) ?? {
        id: null,
        status: null,
        reason: item.data.key === "REQ-075" ? "preview_disabled" : null,
        expiresAt: null,
        mode: null,
        etag: null,
      };
      const next =
        view.status === "requested" ? "building" : view.status === "building" ? "ready" : view.status;
      setPreview(key, { ...view, status: next });
      return view;
    },
    async openPreview(input) {
      if (!options.online() || options.scenario === "offline")
        return { kind: "blocked", reasons: ["offline"] };
      if (!options.locks) return { kind: "blocked", reasons: ["locks_unavailable"] };
      if (gaps.has(input.projectId)) return { kind: "blocked", reasons: ["stream_gap"] };
      const view = await this.currentPreview(input.projectId, input.requestId);
      if (view.reason === "preview_disabled") return { kind: "blocked", reasons: ["preview_disabled"] };
      const gate = read(input.projectId).gates.find(
        (g) =>
          g.requestId === input.requestId &&
          g.state === "pending" &&
          !g.closedAt &&
          (g.gate === "design" || g.gate === "pr"),
      );
      if (!gate) return { kind: "blocked", reasons: ["not_allowed"] };
      const id = "1234567890abcdef";
      const expiresAt = new Date(Date.now() + 600000).toISOString();
      const intent = `${input.projectId}:${input.idempotencyKey}`;
      if (hasPreviewIntent(intent) || (view.status && !["closed", "failed"].includes(view.status))) {
        if (!hasPreviewIntent(intent)) rememberPreviewIntent(intent);
        return {
          kind: "recorded",
          value: {
            id,
            origin: `https://pv-${id}.localhost:8444`,
            token: null,
            expiresAt: view.expiresAt ?? expiresAt,
          },
        };
      }
      rememberPreviewIntent(intent);
      setPreview(`${input.projectId}:${input.requestId}`, {
        id,
        status: "requested",
        reason: null,
        expiresAt,
        mode: "static_html",
        etag: '"preview-1"',
      });
      return {
        kind: "recorded",
        value: { id, origin: `https://pv-${id}.localhost:8444`, token: "fixture-once", expiresAt },
      };
    },
    async closePreview(input) {
      if (!options.online() || options.scenario === "offline")
        return { kind: "blocked", reasons: ["offline"] };
      if (!options.locks) return { kind: "blocked", reasons: ["locks_unavailable"] };
      if (gaps.has(input.projectId)) return { kind: "blocked", reasons: ["stream_gap"] };
      if (!authorized(input.projectId)) return { kind: "blocked", reasons: ["project_unavailable"] };
      const key = `${input.projectId}:${input.requestId}`;
      const view = getPreview(key);
      if (!view || view.id !== input.previewId || view.etag !== input.etag)
        return { kind: "blocked", reasons: ["project_unavailable"] };
      setPreview(key, { ...view, status: "closed", reason: null });
      return { kind: "recorded", value: {} };
    },

    acknowledgeNotice: () => options.notice?.clear(),
    ...createRepositoryClient(options, authorized, (id) => gaps.has(id), notify),
    ...bootstrapFixture(options),
    async createProject(input, key) {
      if (!options.online() || options.scenario === "offline") throw new Error("offline");
      if (options.libraryOwner === false) throw new Error("not_found");
      if (!input.name.trim() || input.name.includes("\0")) throw new Error("invalid_request");
      if (!/^[A-Za-z0-9_-]{1,100}$/.test(key)) throw new Error("invalid_idempotency_key");
      const storageKey = "aegisflow-fixture-created-projects";
      const entries = Object.assign(
        Object.create(null),
        JSON.parse(options.storage.getItem(storageKey) ?? "{}"),
      ) as Record<string, { name: string; projectId: string }>;
      const existing = entries[key];
      if (existing) {
        if (existing.name !== input.name) throw new Error("idempotency_conflict");
        return { projectId: existing.projectId };
      }
      const projectId = options.id();
      entries[key] = { name: input.name, projectId };
      options.storage.setItem(storageKey, JSON.stringify(entries));
      return { projectId };
    },
    async listProjects() {
      const entries = JSON.parse(
        options.storage.getItem("aegisflow-fixture-created-projects") ?? "{}",
      ) as Record<string, { name: string; projectId: string }>;
      return [
        ...projects
          .filter((p) => authorized(p.projectId))
          .map((p) => ({ projectId: p.projectId, name: p.projectName })),
        ...Object.values(entries)
          .filter(() => options.libraryOwner !== false)
          .map((p) => ({ projectId: p.projectId, name: p.name.trim() })),
      ];
    },
    async getCommandStatus(statusUrl) {
      const url = sameOriginStatusUrl(statusUrl, options.origin ?? "http://localhost");
      const item = pending.get(new URL(url).pathname);
      if (!item || !authorized(item.action.input.projectId)) return deny();
      if (!options.online() || options.scenario === "offline")
        return { kind: "blocked", reasons: ["offline"] };
      if (item.result) return item.result as Awaited<ReturnType<StudioClient["getCommandStatus"]>>;
      if (++item.looks < 2) return { kind: "pending", statusUrl: new URL(url).pathname };
      item.result = await write(item.action, true);
      return item.result as Awaited<ReturnType<StudioClient["getCommandStatus"]>>;
    },
    async agents() {
      return {
        stages: [
          ...new Set(
            Object.values(registry.workflows).flatMap((w) => [
              ...w.planning,
              ...(w.after_plan ?? []),
              ...w.design.stages,
              ...w.per_task,
              w.final.prepare,
              ...w.final.stages,
            ]),
          ),
        ]
          .filter((id) => id in registry.stages)
          .map((id) => {
            const stage = registry.stages[id as keyof typeof registry.stages];
            return {
              id,
              label: stage.label,
              kind: stage.kind,
              role: stage.role,
              scope: stage.scope,
              cli: stage.cli ? { default: stage.cli.default } : null,
              modelTier: stage.model_tier ?? null,
              permissions: {
                read: stage.scope === "task" ? ("task_scope" as const) : ("declared_inputs" as const),
                write: stage.write_mode === "isolated_copy" ? ("isolated_copy" as const) : ("none" as const),
                network: "none" as const,
                commands: stage.kind === "llm" ? ("sandbox_free" as const) : ("none" as const),
                tools: stage.kind === "llm" ? ["read_file" as const, "run_command" as const] : [],
              },
              budget: stage.budget ?? null,
              skills: sampleSkills
                .filter((skill) => skill.stages.includes(id))
                .map(({ id: skillId, summary, available, reason }) => ({
                  id: skillId,
                  summary,
                  available,
                  reason,
                  conditions: null,
                })),
            };
          }),
        unsupported: ["graphify", "mcp", "conversation_compression"],
      };
    },
    async testReport(projectId, requestId) {
      const request = read(projectId).requests.find((r) => r.data.request_id === requestId);
      if (!request) throw new Error("project_unavailable");
      const state =
        request.data.key === "REQ-071" ? "sealed" : request.data.key === "REQ-073" ? "refused" : "waiting";
      return {
        headSha: null,
        impacts: fixtureImpact(
          request.data.key,
          request.steps.find((step) => step.taskKey !== null)?.taskKey ?? null,
        ),
        impactsTruncated: false,
        state,
        verifiedSha: null,
        verifiedAt: null,
        truncated: false,
        criteria:
          state === "waiting"
            ? []
            : [
                {
                  id: "criterion",
                  text: "The request works",
                  how: "test",
                  required: true,
                  suite: "Acceptance",
                  testId: "works",
                  result: state === "sealed" ? "pass" : "fail",
                },
              ],
        suites:
          state === "waiting"
            ? []
            : [
                {
                  id: "Acceptance",
                  executed: state === "sealed" ? 12 : 8,
                  passed: state === "sealed" ? 12 : 7,
                  failed: state === "sealed" ? 0 : 1,
                  skipped: 0,
                  previousExecuted: 12,
                },
              ],
        scanned: state !== "waiting",
        findings:
          state === "refused"
            ? [
                {
                  tool: "scanner",
                  rule: "scope",
                  file: `${"long-path".repeat(25)}.ts`,
                  line: 12,
                  severity: "high",
                  status: "open",
                },
              ]
            : [],
        reasons: state === "refused" ? [{ code: "verify_failed", items: ["Acceptance"] }] : [],
      };
    },
    async getDelivery(projectId, requestId) {
      const snapshot = read(projectId);
      const request = snapshot.requests.find((r) => r.data.request_id === requestId);
      if (!request) throw new Error("project_unavailable");
      const fixture = deliveryFixtures[request.data.key];
      if (fixture) return structuredClone(fixture);
      const pr = snapshot.artifacts.findLast(
        (artifact) => artifact.data.request_id === requestId && artifact.content.kind === "pr",
      );
      if (pr?.content.kind === "pr") {
        return {
          mode: "simulated",
          repository: pr.content.value.repo,
          branch: pr.content.value.branch,
          baseSha: pr.content.value.base_sha,
          headSha: pr.content.value.head_sha,
          number: pr.content.value.number,
          url: pr.content.value.url,
          mergeReasons: [],
          checkedAt: null,
          mergeSupported: true,
          reason: null,
          push: { previousHeadSha: null, settledAt: null, state: "confirmed" },
          pull: { previousHeadSha: null, settledAt: null, state: "confirmed" },
          merge: { state: "none", sha: null, source: null, verification: null, checkedAt: null },
          close: { state: "none", code: null, settledAt: null },
          carriedApprovals: [],
        };
      }
      return {
        mode: "none",
        repository: null,
        branch: null,
        baseSha: null,
        headSha: null,
        number: null,
        url: null,
        mergeReasons: [],
        checkedAt: null,
        mergeSupported: null,
        reason: null,
        push: { previousHeadSha: null, settledAt: null, state: "none" },
        pull: { previousHeadSha: null, settledAt: null, state: "none" },
        merge: { state: "none", sha: null, source: null, verification: null, checkedAt: null },
        close: { state: "none", code: null, settledAt: null },
        carriedApprovals: [],
      };
    },
    async context(projectId, runId) {
      const snapshot = read(projectId);
      if (!snapshot.stageRuns.some((run) => run.data.stage_run_id === runId))
        throw new Error("project_unavailable");
      const run = snapshot.stageRuns.find((entry) => entry.data.stage_run_id === runId)!;
      const sampleRequestForTrace = snapshot.requests.some(
        (request) => request.data.request_id === run.data.request_id && request.data.key === "REQ-072",
      );
      const blocked = snapshot.requests.some(
        (request) => request.data.request_id === run.data.request_id && request.data.key === "REQ-079",
      );
      return {
        attempts: snapshot.attempts
          .filter((a) => a.data.stage_run_id === runId)
          .map((a) => ({
            number: a.data.generation,
            status: blocked ? "blocked" : "compiled",
            reason: blocked ? "rule_conflict" : null,
            blockedItems: blocked ? ["AGENTS.md:2"] : [],
            baseSha: null,
            manifestDigest: null,
            estimatedTokens: 120,
            windowTokens: 1000,
            inputTokens: blocked ? null : 100,
            outputTokens: blocked ? null : 20,
            parts: [
              { name: "frame", kind: "frame", required: true, tokens: 40 },
              { name: "stage_prompt", kind: "prompt", required: true, tokens: 40 },
              { name: "request", kind: "request", required: true, tokens: 40 },
            ],
            dropped: [],
            rules: [{ path: "AGENTS.md", start: 1, end: 2, reason: "required", required: true }],
            skills: [{ id: "api-design-principles", source: "shared", reason: "required" }],
            skipped:
              projectId === "fixture-sandbox" &&
              registry.stages[run.data.stage_id].outputs.some((output) => output.name === "system_design")
                ? [{ id: "shop-extra", kind: "skill", reason: "over_limit" }]
                : [{ id: "docs/example.md", kind: "source", reason: "path_missing" }],
            missingSkills: [],
            knowledge: [],
            ...(sampleRequestForTrace &&
            snapshot.attempts.some(
              (entry) =>
                entry.data.stage_run_id === runId &&
                entry.data.error_kind === "test_fail" &&
                entry.data.generation === 1,
            ) &&
            a.data.generation <= 2
              ? libraryTrace(a.data.generation)
              : { library: [], libraryOmitted: [] }),
            tools: [],
            commands: "none",
            network: "none",
            write: "none",
            modelTier: null,
            cli: null,
            outputs: blocked ? [] : [{ sha256: sampleOutputDigest, size: 14 }],
          })),
      };
    },
    screenshotUrl(projectId, _requestId, sha256) {
      if (!authorized(projectId) || !/^[a-f0-9]{64}$/i.test(sha256)) return null;
      const shot = screenshots().find((item) => item.sha256 === sha256);
      return shot ? `/${shot.path}` : null;
    },
    outputUrl(projectId, runId, number, sha256) {
      if (!authorized(projectId)) throw new Error("project_unavailable");
      if (sha256 === sampleOutputDigest) return "data:text/plain;charset=utf-8,Sample%20output%0A";
      return `/api/v1/projects/${encodeURIComponent(projectId)}/stage-runs/${encodeURIComponent(runId)}/attempts/${number}/outputs/${encodeURIComponent(sha256)}`;
    },
    ...evaluationFixture(options),
    ...accountsFixture(options),
    ...assignmentsFixture(options),
    ...managerFixture(
      options,
      projects.filter((p) => authorized(p.projectId)).map((p) => p.projectId),
      read,
    ),
    ...agents,
    ...drafts,
    ...askClient,
    ...agentSuggestionsFixture(drafts.createDraft, agents.agentRegistry),
    ...knowledge.client,
    ...skillsFixture(projects, authorized, options.storage),
    ...skillAddFixture(options.storage, options.libraryOwner ?? true),
    ...systemFixture(options.libraryOwner ?? true, options.scenario),
    ...libraryFixture({
      projects,
      policy: drafts.librarySnapshot,
      storage: options.storage,
      locks: options.locks,
      clock: options.clock,
      owner: options.libraryOwner ?? true,
      unavailable: () => options.libraryUnavailable ?? false,
      canRead: (projectId) =>
        allowed.includes(projectId) ||
        (options.readableProjects === undefined && projectId === "fixture-no-repository"),
    }),
    async portfolio(since): Promise<import("../studio-client").Portfolio> {
      const a = { id: "fixture-workspace", name: "Atlas" };
      const b = { id: "fixture-sandbox", name: "Beacon" };
      const quota = (id: string) => {
        const waits = authorized(id)
          ? read(id).requests.flatMap((r) => (r.quotaWait ? [r.quotaWait] : []))
          : [];
        return {
          waitingQuota: waits.length,
          nextQuotaTryAt: waits.map((w) => w.nextTryAt).sort()[0] ?? null,
        };
      };
      return {
        agentVersionState: options.agentVersionState ?? "ok",
        projects: [
          {
            ...a,
            openRequests: { planning: 2 },
            runs: { queued: 1, running: 1 },
            ...quota(a.id),
            waitingDependencies: 1,
            tokensToday: null,
            dailyLimit: null,
          },
          {
            ...b,
            openRequests: { running: 1 },
            runs: { queued: 0, running: 1 },
            ...quota(b.id),
            waitingDependencies: 0,
            tokensToday: 0,
            dailyLimit: 1000,
          },
        ],
        waitingForOwner: {
          total: 7,
          items: ["plan", "design", "pr", "blocked", "failed", "dependency_cancelled"].map((kind, i) => ({
            project: i % 2 ? b : a,
            requestId: `request-${i}`,
            key: `REQ-${i}`,
            title: `Request ${i}`,
            since: "2026-01-01T00:00:00Z",
            kind,
            reason: kind === "blocked" ? "input_missing" : null,
            gateRunId: i < 3 ? `gate-${i}` : null,
          })),
        },
        digest: {
          since,
          until: new Date().toISOString(),
          entries: [{ code: "requests_created", count: 3, sources: [{ project: a, key: "REQ-0" }] }],
        },
      };
    },
    async settings() {
      if (options.scenario === "error") throw new Error("fixture_error");
      return {
        runRevision: 0,
        settingDetails: Object.fromEntries(
          (Object.keys(settingDefaults) as SettingKey[]).map((key) => [key, settingDetail(key)]),
        ),
        execution: "simulated",
        github: "simulated",
        merge: false,
        dependencies: settingDetail("dependencies").value === "on",
        previews: settingDetail("previews").value === "on",
        bootstrap: false,
        knowledge: settingDetail("knowledge").value === "on",
        timezone: String(settingDetail("timezone").value),
        claudeModelCheap: "claude-haiku-5-5",
        claudeModelStrong: "claude-sonnet-5-6",
        codexModelCheap: null,
        codexModelStrong: null,
        secondCliConfigured: false,
        claudeConfigured: true,
        codexConfigured: false,
        gitleaksConfigured: false,
        semgrepConfigured: false,
        browserConfigured: false,
        keyConfigured: false,
        projectDayTokens: 100000,
        globalDayTokens: 200000,
      };
    },
    async bootstrapTokenStatus() {
      return {
        stored: false,
        storedAt: null,
        checkedAt: null,
        lastUsedAt: null,
        result: null,
        permissions: [],
        revision: 1,
        etag: '"bootstrap-token-1"',
        draftId: null,
        state: null,
        draftResult: null,
      };
    },
    async saveBootstrapToken() {},
    async removeBootstrapToken() {},
    async passwordLogin() {
      return {
        required: passwordLoginRequired,
        revision: passwordLoginRevision,
        etag: `"setting:password_login-${passwordLoginRevision}"`,
      };
    },
    async changePasswordLogin(input) {
      if (input.revision !== passwordLoginRevision) throw new Error("stale");
      passwordLoginRequired = input.required;
      passwordLoginRevision++;
    },
    async defaultLanguage() {
      const value = settingDetail("language").value;
      return value === "vi" || value === "en" ? value : null;
    },
    async diagnostics(lang) {
      return {
        text:
          lang === "vi"
            ? "Gói chẩn đoán YuCrew\nNền tảng: Chưa có số liệu\nRepository: [ĐÃ CHE]"
            : "YuCrew diagnostic package\nPlatform: No data\nRepository: [MASKED]",
        createdAt: new Date().toISOString(),
      };
    },
    async setting(key) {
      const revision = settingRevisions.get(key) ?? 0;
      return { ...settingDetail(key), revision, etag: `"setting:${key}-${revision}"` };
    },
    async changeSetting(input) {
      const previous = settingCommands.get(input.idempotencyKey);
      if (previous) return previous;
      const revision = settingRevisions.get(input.key) ?? 0;
      if (input.etag !== `"setting:${input.key}-${revision}"` || input.revision !== revision)
        return { kind: "stale", currentRevision: revision };
      if (
        input.key === "execution" &&
        input.value === "claude" &&
        settingDetail("execution").value === "simulated" &&
        !input.realExecutionConfirmed
      )
        return { kind: "conflict", code: "real_execution_confirmation_required" };
      const before = settingDetail(input.key).value;
      if (input.key === "execution" && input.value === "claude" && before === "simulated") {
        settingChanges.set(input.key, [
          {
            who: "owner",
            when: new Date().toISOString(),
            fromValue: "simulated",
            toValue: "claude",
            revision: revision + 1,
          },
        ]);
      }
      if (input.value === undefined) settingValues.delete(input.key);
      else settingValues.set(input.key, input.value);
      settingRevisions.set(input.key, revision + 1);
      const result = { kind: "recorded" as const, value: { revision: revision + 1 } };
      settingCommands.set(input.idempotencyKey, result);
      if (options.fault?.drop) {
        options.fault.drop = false;
        throw new Error("response_lost");
      }
      return result;
    },
    async runtime() {
      if (options.scenario === "error") throw new Error("fixture_error");
      return runtimeFixtureSchema.parse({
        running: [],
        runningTotal: 0,
        routes: Object.entries(registry.stages)
          .filter(([, stage]) => stage.kind === "llm" && stage.cli)
          .map(([id, stage]) => ({
            id,
            label: stage.label,
            cli: stage.cli!.default,
            model: stage.model_tier === "strong" ? "sample-strong" : "sample-cheap",
            account: {
              id: stage.cli!.default === "codex" ? "codex-1" : "claude-1",
              label: stage.cli!.default === "codex" ? "Codex" : "Claude",
              status: "active",
            },
            reason: null,
          })),
        rolesProblem: null,
        roles: Object.entries(registry.route_rules?.roles ?? {}).map(([role, rule]) => ({
          role,
          level: rule.tier,
          order: rule.cli,
          choices: (rule.tier === "risk" ? (["cheap", "strong"] as const) : [rule.tier]).map((tier) => ({
            tier,
            cli: rule.cli[0],
            model: `sample-${tier}`,
            account: {
              id: rule.cli[0] === "codex" ? "codex-1" : "claude-1",
              label: rule.cli[0] === "codex" ? "Codex" : "Claude",
            },
            reason: null,
            nextTryAt: null,
            skipped: [],
          })),
        })),
        quota: ["claude", "codex"].map((cli) => ({
          cli,
          state: "unknown" as const,
          lastExhaustedAt: null,
          lastSucceededAt: null,
        })),
        profiles:
          options.scenario === "empty"
            ? []
            : [
                {
                  id: "claude-linux",
                  cli: "claude",
                  os: "linux",
                  backend: null,
                  status: "blocked",
                  lockReasons: ["not_certified", "not_enabled", "probe_stale"],
                  certifiedVersion: null,
                  installedVersion: null,
                  certifiedAt: null,
                  enabledAt: null,
                  checkedAt: null,
                  etag: '"c3f58b2a8e73087d59124a3d:1"',
                  revision: 1,
                  recheckNeeded: false,
                  report: null,
                  runningStages: 0,
                },
                {
                  id: "codex-linux",
                  cli: "codex",
                  os: "linux",
                  backend: null,
                  status: "blocked",
                  lockReasons: ["not_certified", "probe_stale"],
                  certifiedVersion: null,
                  installedVersion: null,
                  certifiedAt: null,
                  enabledAt: null,
                  checkedAt: null,
                  etag: '"5d397d86717a42f5df0cb362:1"',
                  revision: 1,
                  recheckNeeded: false,
                  report: null,
                  runningStages: 0,
                },
              ],
        accounts: [],
        slots: { inUse: 2, limit: 3 },
      });
    },
    async runtimeProfile() {
      if (options.scenario === "error") throw new Error("response_lost");
    },
    async systemCertify() {
      return { commandId: "fixture-certification" };
    },
    async systemCommand() {
      return { state: "done", code: null, progress: null, report: null, revision: 1 };
    },
    now: options.clock,
    async audit(projectId, query) {
      const request = projectId ? read(projectId).requests[0]?.data : undefined;
      const sources = ["audit_log", "approval", "manager_decision", "event"];
      const items = sources.map((source, index) => ({
        id: String(index),
        at: new Date(Date.UTC(2026, 11, 24, 12 - index)).toISOString(),
        source,
        action: "recorded",
        actor: { kind: "system", id: null },
        requestId: source === "manager_decision" ? (request?.request_id ?? null) : null,
        requestKey: source === "manager_decision" ? (request?.key ?? null) : null,
        target: null,
        detail:
          source === "manager_decision"
            ? { before: { extra_attempts: 0 }, after: { extra_attempts: 1 }, rule: null }
            : { revision: index + 1 },
        detailOmitted: index === 0,
      }));
      const filtered = items.filter(
        (item) =>
          (!query.source || item.source === query.source) &&
          (!query.requestId || item.requestId === query.requestId),
      );
      const offset = query.cursor ? Number(query.cursor) : 0;
      return {
        items: filtered.slice(offset, offset + 2),
        nextCursor: offset + 2 < filtered.length ? String(offset + 2) : null,
      };
    },
    async guardrails(projectId) {
      read(projectId);
      return {
        fromAt: "2026-11-24T00:00:00Z",
        toAt: "2026-12-24T00:00:00Z",
        decisions: { retry: 2 },
        decisionsMissingRule: 1,
        attempts: { timeout: 1 },
        extraGranted: 2,
        extraRefused: 0,
        gates: { approved: 1, rejected: 0 },
        blocked: { waiting: 1 },
        blockedMissingReason: 0,
        extraPerRequest: { feature: 2 },
        extraPerCause: { timeout: { count: 1, scope: "request" } },
        sandboxSlots: 3,
      };
    },
    async usageSummary(projectId, options) {
      const summary = fixtureSummary(read(projectId), options);
      const calls = (await askClient.askCalls({ status: "settled", cursor: null })).items.filter((call) =>
        call.projectIds.includes(projectId),
      );
      return addAskCosts(summary, calls, options);
    },
    async usageCalls(projectId, query) {
      const snapshot = read(projectId);
      const items = snapshot.attempts
        .flatMap((attempt) => {
          const run = snapshot.stageRuns.find((item) => item.data.stage_run_id === attempt.data.stage_run_id);
          if (!run) return [];
          const request = snapshot.requests.find((item) => item.data.request_id === run.data.request_id);
          const task = snapshot.tasks.find((item) => item.data.task_id === run.data.task_id);
          if (!request) return [];
          const records = attempt.usage?.length
            ? attempt.usage
            : attempt.endedAt && ((attempt.reservedTokens ?? 0) > 0 || (attempt.pendingTokens ?? 0) > 0)
              ? [null]
              : [];
          return records.flatMap((record) => {
            const observedAt = record?.observed_at ?? attempt.endedAt ?? attempt.startedAt;
            const day = new Intl.DateTimeFormat("en-CA", {
              timeZone: "Asia/Ho_Chi_Minh",
              year: "numeric",
              month: "2-digit",
              day: "2-digit",
            }).format(new Date(observedAt));
            if ((query.from && day < query.from) || (query.to && day > query.to)) return [];
            const group = {
              stage: run.data.stage_id,
              task: task?.data.task_id ?? null,
              request: request?.data.request_id ?? null,
              model: record?.model ?? attempt.data.model,
              day,
              cli: record?.cli ?? attempt.data.cli,
              provider: record?.provider ?? null,
              project: projectId,
            }[query.by];
            if ((group ?? "") !== query.key) return [];
            return [
              {
                source: "stage" as const,
                recordId: record?.usage_id ?? null,
                projectId,
                requestId: run.data.request_id,
                requestKey: request.data.key,
                taskKey: task?.title ?? null,
                stageId: run.data.stage_id,
                attemptId: attempt.data.attempt_id,
                generation: attempt.data.generation,
                cli: record?.cli ?? attempt.data.cli,
                provider: record?.provider ?? null,
                model: record?.model ?? attempt.data.model,
                observedAt,
                input: record?.input_total ?? null,
                cacheRead: record?.cache_read ?? null,
                cacheWrite: record?.cache_write ?? null,
                output: record?.output_total ?? null,
                complete: record?.total_status === "complete",
                cost: null,
                currency: null,
                reservationStatus: null,
              },
            ];
          });
        })
        .sort((left, right) => (right.observedAt ?? "").localeCompare(left.observedAt ?? ""));
      const offset = query.cursor ? Number(query.cursor) : 0;
      const selected = items.slice(offset, offset + 50);
      return { items: selected, nextCursor: items.length > offset + 50 ? String(offset + 50) : null };
    },
    async allUsageSummary(options) {
      const sources = projects
        .filter((project) => authorized(project.projectId))
        .map((project) => ({
          projectId: project.projectId,
          projectName: project.projectName,
          snapshot: read(project.projectId),
        }));
      if (!sources.length) throw new Error("project_unavailable");
      const summary = fixtureAllSummary(sources, options);
      const calls = (await askClient.askCalls({ status: "settled", cursor: null })).items;
      return addAskCosts(summary, calls, options);
    },
    async budget(projectId, requestId) {
      return fixtureBudget(read(projectId), requestId, options.clock());
    },
    async dailyLimit(projectId, cursor) {
      if (projectId && !authorized(projectId)) throw new Error("project_unavailable");
      if (options.scenario === "error") throw new Error("fixture_error");
      const key = projectId ?? "global";
      const saved = dailyPolicies.get(key);
      const history = saved?.history ?? [];
      const offset = cursor ? Number(cursor) : 0;
      return {
        dayTokens: saved?.dayTokens ?? 100_000,
        dayTokensSource: saved ? "policy" : "settings",
        alertPercent: saved?.alertPercent ?? 80,
        alertPercentSource: saved ? "policy" : "settings",
        spent: 250,
        held: 50,
        pending: 10,
        revision: saved?.revision ?? 0,
        timezone: "Asia/Ho_Chi_Minh",
        history: history.slice(offset, offset + 20),
        nextCursor: offset + 20 < history.length ? String(offset + 20) : null,
        etag: `\"daily-${key}-${saved?.revision ?? 0}\"`,
      };
    },
    async changeDailyLimit(input) {
      if (input.projectId && !authorized(input.projectId))
        return { kind: "blocked", reasons: ["project_unavailable"] };
      if (
        !Number.isSafeInteger(input.dayTokens) ||
        input.dayTokens < 1 ||
        input.alertPercent < 1 ||
        input.alertPercent > 100 ||
        !input.reason.trim()
      )
        return { kind: "blocked", reasons: ["reason_required"] };
      const key = input.projectId ?? "global";
      const commandKey = `${key}:${input.idempotencyKey}`;
      const body = JSON.stringify([input.revision, input.dayTokens, input.alertPercent, input.reason]);
      const previous = dailyCommands.get(commandKey);
      if (previous)
        return previous.body === body ? previous.result : { kind: "conflict", code: "idempotency_conflict" };
      const current = dailyPolicies.get(key);
      const revision = current?.revision ?? 0;
      if (input.etag !== `\"daily-${key}-${revision}\"` || input.revision !== revision)
        return { kind: "stale", currentRevision: revision };
      const nextRevision = revision + 1;
      const history = [
        {
          time: options.clock(),
          dayTokens: input.dayTokens,
          alertPercent: input.alertPercent,
          actorName: "Owner",
          reason: input.reason.trim(),
          revision: nextRevision,
        },
        ...(current?.history ?? []),
      ];
      dailyPolicies.set(key, {
        dayTokens: input.dayTokens,
        alertPercent: input.alertPercent,
        revision: nextRevision,
        history,
      });
      const result = { kind: "recorded", value: { revision: nextRevision } } as const;
      dailyCommands.set(commandKey, { body, result });
      return result as import("../studio-client").CommandResult<{ revision: number }>;
    },
    async pausePreview(projectId) {
      if (options.scenario === "error") throw new Error("fixture_error");
      return pausePreview(projectId);
    },
    async pauseAll(input) {
      if (!authorized(input.projectId)) return { kind: "blocked", reasons: ["project_unavailable"] };
      if (!options.online() || options.scenario === "offline")
        return { kind: "blocked", reasons: ["offline"] };
      if (!options.locks) return { kind: "blocked", reasons: ["locks_unavailable"] };
      const commandKey = `${input.projectId}:${input.idempotencyKey}`;
      const body = canonical({ digest: input.digest });
      const prior = pauseCommands.get(commandKey);
      if (prior)
        return prior.body === body ? prior.result : { kind: "conflict", code: "idempotency_conflict" };
      return options.locks.request(STORAGE_KEY, async () => {
        const loaded = load(options.storage);
        const index = loaded.data.projects.findIndex((item) => item.projectId === input.projectId);
        if (index < 0) return { kind: "blocked", reasons: ["project_unavailable"] };
        const current = loaded.data.projects[index];
        const preview = pausePreview(input.projectId, current);
        if (input.digest !== preview.digest)
          return {
            kind: "stale",
            currentRevision: Math.max(
              1,
              ...preview.requests.map((item) => item.revision),
              ...preview.inProgress.map((item) => item.revision),
            ),
          };
        let next = structuredClone(current);
        const results: PauseAllResult[] = preview.requests.map((item) => ({
          id: item.id,
          key: item.key,
          result: item.running ? "pausing" : "paused",
        }));
        for (const item of preview.requests) {
          const request = next.requests.find((candidate) => candidate.data.request_id === item.id);
          if (!request) continue;
          const reduced = reduce(next, {
            ...meta(),
            operation: "control",
            input: {
              projectId: input.projectId,
              requestId: item.id,
              revision: request.revision,
              etag: request.etag,
              action: "pause",
              idempotencyKey: `${input.idempotencyKey}:${item.id}`,
            },
          });
          if (reduced.result.kind !== "recorded")
            return reduced.result as CommandResult<{ results: PauseAllResult[] }>;
          next = reduced.next;
        }
        results.push(
          ...preview.inProgress.map((item) => ({ id: item.id, key: item.key, result: item.reason })),
        );
        if (preview.requests.length) {
          loaded.data.projects[index] = next;
          save(options.storage, loaded.data);
          notify(input.projectId);
        }
        const result: CommandResult<{ results: PauseAllResult[] }> = { kind: "recorded", value: { results } };
        pauseCommands.set(commandKey, { body, result });
        if (options.fault?.drop || scenarioDrop) {
          if (options.fault) options.fault.drop = false;
          scenarioDrop = false;
          throw new Error("response_lost");
        }
        return result;
      });
    },
    async raiseBudget(input) {
      return typed(await write({ ...meta(), operation: "raise-budget", input }), isControl);
    },
    async reservations(projectId, status, cursor) {
      const snapshot = read(projectId);
      const items = snapshot.attempts
        .filter((a) => status === "pending" && (a.pendingTokens ?? 0) > 0)
        .map((a) => {
          const run = snapshot.stageRuns.find((r) => r.data.stage_run_id === a.data.stage_run_id);
          return {
            id: a.data.attempt_id,
            attemptId: a.data.attempt_id,
            requestId: run?.data.request_id ?? null,
            stageId: run?.data.stage_id ?? null,
            held: a.pendingTokens!,
            reserved: a.reservedTokens ?? a.pendingTokens!,
            spent: a.fixtureSettledTokens ?? 0,
            pendingSince: a.endedAt,
          };
        });
      const offset = cursor ? Number(cursor) : 0;
      return {
        items: items.slice(offset, offset + 50),
        nextCursor: offset + 50 < items.length ? String(offset + 50) : null,
      };
    },
    async resolveReservation(input) {
      return write({ ...meta(), operation: "resolve-reservation", input });
    },
    async serviceHealth() {
      return { worker: "ok", servicePaused: false, lastSeenAt: null };
    },
    async snapshot(projectId) {
      const snapshot = { ...read(projectId), knowledgeWaiting: knowledge.waiting(projectId) };
      gaps.delete(projectId);
      subscriptions.get(projectId)?.forEach((s) => {
        s.after = Math.max(s.after, snapshot.streamSeq);
      });
      return snapshot;
    },
    subscribe(projectId, after, onChange, onStale) {
      if (!authorized(projectId)) throw new Error("project_unavailable");
      const sub = { after, onChange, onStale };
      let subs = subscriptions.get(projectId);
      if (!subs) {
        subs = new Set();
        subscriptions.set(projectId, subs);
      }
      subs.add(sub);
      if (!detach)
        detach = options.onStorage((key) => {
          if (key === STORAGE_KEY || key === null) for (const id of subscriptions.keys()) notify(id);
        });
      notify(projectId);
      return () => {
        subs.delete(sub);
        if ([...subscriptions.values()].every((s) => !s.size)) {
          detach?.();
          detach = null;
        }
      };
    },
    async designThreads(projectId, requestId) {
      const snapshot = read(projectId);
      if (!snapshot.requests.some((r) => r.data.request_id === requestId))
        throw new Error("project_unavailable");
      const state = load(options.storage).data.projects.find((p) => p.projectId === projectId)!;
      const check = newestCheck(state, requestId);
      return (state.designThreads ?? [])
        .filter((t) => t.requestId === requestId)
        .map(({ requestId: ignored, ...thread }) => {
          void ignored;
          return {
            ...thread,
            etag: etag(thread.id, thread.revision),
            place: place(
              { ...thread, requestId },
              objectsAt(state, requestId, thread.openedDigest),
              check ? objectsAt(state, requestId, check.data.sha256) : null,
            ),
          };
        });
    },
    async openDesignThread(input) {
      return write({ ...meta(), operation: "open-design-thread", input });
    },
    async closeDesignThread(input) {
      return write({ ...meta(), operation: "close-design-thread", input });
    },
    async recordCurrentState(input) {
      if (options.agentVersionState && options.agentVersionState !== "ok")
        return { kind: "blocked", reasons: [options.agentVersionState] };
      return typed(
        await write({
          ...meta(),
          operation: "create",
          recordCurrentState: true,
          input: { ...currentStateRequest, projectId: input.projectId, idempotencyKey: input.idempotencyKey },
        }),
        isKey,
      );
    },
    async createRequest(input) {
      if (options.agentVersionState && options.agentVersionState !== "ok")
        return { kind: "blocked", reasons: [options.agentVersionState] };
      return typed(await write({ ...meta(), operation: "create", input }), isKey);
    },
    async recreateWithLibrary(input) {
      return typed(await write({ ...meta(), operation: "recreate-library", input }), isKey);
    },
    async decide(input) {
      return typed(await write({ ...meta(), operation: "decide", input }), isDecision);
    },
    async closePr(input, reason) {
      return typed(await write({ ...meta(), operation: "close-pr", input, reason }), isControl);
    },
    async control(input) {
      return typed(await write({ ...meta(), operation: "control", input }), isControl);
    },
    async retry(input) {
      return typed(await write({ ...meta(), operation: "retry", input }), isControl);
    },
    simulation: {
      async advance(input) {
        return typed(await write({ ...meta(), operation: "advance", input }), isControl);
      },
      async reset() {
        if (!options.online() || options.scenario === "offline") throw new Error("offline");
        if (!options.locks) throw new Error("locks_unavailable");
        await options.locks.request(STORAGE_KEY, async () => {
          if (!options.online() || options.scenario === "offline") throw new Error("offline");
          if (allowed.some((id) => gaps.has(id))) throw new Error("stream_gap");
          const loaded = load(options.storage);
          for (const initial of projects.filter((p) => authorized(p.projectId))) {
            const index = loaded.data.projects.findIndex((p) => p.projectId === initial.projectId);
            const reset = structuredClone(initial);
            reset.streamSeq = Math.max(reset.streamSeq, loaded.data.projects[index].streamSeq) + 1;
            reset.notice = "reset";
            loaded.data.projects[index] = reset;
          }
          const initialRepositories = repositorySeed();
          loaded.data.repositories.repositories = [
            ...loaded.data.repositories.repositories.filter((r) => !authorized(r.data.project_id)),
            ...initialRepositories.repositories.filter((r) => authorized(r.data.project_id)),
          ];
          loaded.data.repositories.operations = loaded.data.repositories.operations.filter(
            (o) => !authorized(o.data.project_id),
          );
          loaded.data.repositories.receipts = loaded.data.repositories.receipts.filter(
            (r) => !authorized(r.projectId),
          );
          save(options.storage, loaded.data);
          for (const id of allowed) notify(id);
        });
      },
    },
  };
  // Đường bootstrap bọc các lệnh đọc và lệnh kho của project mới tạo.
  return Object.assign(
    client,
    bootstrapLinkFixture(options.storage, { ...client }, options.libraryOwner !== false),
  );
}
export function createBrowserFixtureClient(scenario?: Scenario): StudioClient {
  return createFixtureClient({
    origin: window.location.origin,
    notice: {
      pending: () => {
        try {
          return sessionStorage.getItem("aegisflow.reset-notice") === "pending";
        } catch {
          return false;
        }
      },
      set: () => {
        try {
          sessionStorage.setItem("aegisflow.reset-notice", "pending");
        } catch {}
      },
      clear: () => {
        try {
          sessionStorage.removeItem("aegisflow.reset-notice");
        } catch {}
      },
    },
    storage: window.localStorage,
    locks: navigator.locks ?? null,
    clock: () => new Date().toISOString(),
    id: () => crypto.randomUUID(),
    online: () => navigator.onLine,
    scenario,
    onStorage(listener) {
      const handler = (event: StorageEvent) => {
        if (event.storageArea === window.localStorage) listener(event.key);
      };
      window.addEventListener("storage", handler);
      return () => window.removeEventListener("storage", handler);
    },
  });
}

function addAskCosts(
  summary: import("../studio-client").UsageSummary,
  calls: import("@/generated/api").components["schemas"]["AskCallView"][],
  options: { by: import("../studio-client").UsageGroup; from?: string; to?: string },
) {
  for (const call of calls) {
    const day = call.createdAt.slice(0, 10);
    if ((options.from && day < options.from) || (options.to && day > options.to)) continue;
    const labels: Record<string, string> = {
      project: "Ask Manager",
      model: call.model,
      day,
      cli: "Ask Manager",
      provider: "Ask Manager",
      stage: "Ask Manager",
      task: "Ask Manager",
      request: "Ask Manager",
    };
    const label = labels[options.by];
    const key = label === "Ask Manager" ? "ask-manager" : label;
    let row = summary.items.find((item) => item.key === key);
    if (!row) {
      row = {
        ...summary.total,
        key,
        label,
        calls: 0,
        missingCalls: 0,
        spent: 0,
        input: null,
        output: null,
        cacheRead: null,
        cacheWrite: null,
        failedTokens: null,
        repairTokens: null,
        cost: {},
        unpricedCalls: 0,
      };
      summary.items.push(row);
    }
    for (const target of [summary.total, row]) {
      target.calls++;
      target.unpricedCalls++;
      target.spent = (target.spent ?? 0) + call.spent;
    }
  }
  return summary;
}
