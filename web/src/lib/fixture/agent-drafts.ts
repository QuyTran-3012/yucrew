import type { components } from "../../generated/api";
import type {
  AgentActivationClient,
  ActivationResult,
  AgentDraft,
  AgentDraftsClient,
  AgentManagementClient,
  DraftChanges,
  DraftResult,
} from "../agent-management";

import { defaultLibraryStages, fixtureLibraryReleases } from "./library-data";
export { fixtureLibraryReleases } from "./library-data";
type LibraryChange = NonNullable<DraftChanges["library"]>[string];
/** Policy đầy đủ của một thay đổi, như máy chủ ghép: giới hạn mặc định của từng bước rồi tới phần được sửa. */
function libraryView(change: LibraryChange, releases = fixtureLibraryReleases) {
  const release = releases.find((item) => item.digest === change.library_digest);
  return {
    digest: change.library_digest,
    version: release?.version ?? null,
    stacks: release?.stacks.length ?? null,
    cases_stacks: change.cases_stacks,
    stages: defaultLibraryStages.map((stage) => ({
      ...stage,
      ...change.stages.find((item) => item.stage_id === stage.stage_id),
    })),
  };
}

const hasSecret = (value: string) =>
  /(?:-----BEGIN (?:[A-Z0-9]+ )?PRIVATE KEY-----|(?<![A-Za-z0-9])(?:AKIA|ASIA)[A-Z0-9]{16}|(?<![A-Za-z0-9])(?:gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{22,}|sk-[A-Za-z0-9_-]{20,}|xox[baprs]-[A-Za-z0-9-]{20,})|(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}|(?<![A-Za-z0-9])(?:password|secret|token|api_key)\b["']?[ \t]*[=:][ \t]*(?:"[^"\r\n]{16,}"|'[^'\r\n]{16,}'|[^\s"';,]{16,}))/i.test(
    value,
  );

function promptDiff(old: string, next: string): string {
  if (old === next) return "";
  const lines = (value: string) => value.match(/[^\n]*\n|[^\n]+$/g) ?? [];
  const before = lines(old),
    after = lines(next);
  const render = (prefix: string, values: string[]) =>
    values
      .map((line) => prefix + line + (line.endsWith("\n") ? "" : "\n\\ No newline at end of file\n"))
      .join("");
  return `--- old\n+++ new\n@@ -${before.length ? 1 : 0},${before.length} +${after.length ? 1 : 0},${after.length} @@\n${render("-", before)}${render("+", after)}`;
}

export function agentDraftsFixture(
  registry: AgentManagementClient["agentRegistry"],
  setRegistry?: (value: Awaited<ReturnType<AgentManagementClient["agentRegistry"]>>) => void,
  releases: () => typeof fixtureLibraryReleases = () => fixtureLibraryReleases,
): AgentDraftsClient &
  AgentActivationClient & { librarySnapshot(): Promise<components["schemas"]["LibraryPolicyView"]> } {
  const drafts: AgentDraft[] = [];
  const keys = new Map<string, { fingerprint: string; result: DraftResult }>();
  let sequence = 0;
  type Input = {
    key: string;
    id?: string;
    revision?: number;
    etag?: string;
    stageId?: string;
    changes?: DraftChanges;
  };
  async function command(action: string, input: Input): Promise<DraftResult> {
    const fingerprint = JSON.stringify({ action, ...input, key: undefined });
    const prior = keys.get(input.key);
    if (prior)
      return prior.fingerprint === fingerprint
        ? structuredClone(prior.result)
        : { kind: "conflict", code: "idempotency_conflict" };
    const view = (await registry()).value;
    const current = drafts.find((d) => d.id === input.id);
    const stageId = input.stageId ?? current?.stageId;
    const stage = view.stages.find((s) => s.id === stageId && s.editable);
    if (!stage || (action !== "create" && !current)) return { kind: "not_found" };
    const changes = (input.changes ?? current?.changes ?? {}) as DraftChanges;
    if (input.changes) {
      const c = input.changes;
      if (
        [
          ...Object.keys(c.prompts ?? {}),
          ...Object.keys(c.skills ?? {}),
          ...Object.keys(c.token_limit ?? {}),
          ...Object.keys(c.minutes ?? {}),
        ].some((id) => id !== stage.id) ||
        [...Object.keys(c.cli_order ?? {}), ...Object.keys(c.model_tier ?? {})].some(
          (role) => role !== stage.role,
        )
      )
        return { kind: "refused", code: "invalid_request" };
      if (Object.values(c.prompts ?? {}).some((p) => hasSecret(p)))
        return { kind: "refused", code: "prompt_secret" };
      if (c.library && Object.keys(c.library).length && (stage.id !== "plan" || Object.keys(c).length > 1))
        return { kind: "refused", code: "invalid_request" };
    }
    if (current && (current.revision !== input.revision || current.etag !== input.etag))
      return { kind: "stale", currentRevision: current.revision };
    if (current && !["open", "checked"].includes(current.state))
      return { kind: "conflict", code: "draft_closed" };
    function affected(id: string | null, c: AgentDraft["changes"]) {
      const roles = [...Object.keys(c.cli_order ?? {}), ...Object.keys(c.model_tier ?? {})];
      return new Set([
        id,
        ...Object.keys(c.prompts ?? {}),
        ...Object.keys(c.skills ?? {}),
        ...Object.keys(c.token_limit ?? {}),
        ...Object.keys(c.minutes ?? {}),
        ...view.stages.filter((s) => s.editable && roles.includes(s.role)).map((s) => s.id),
      ]);
    }
    const wanted = affected(stage.id, changes);
    if (
      (action === "create" || action === "edit") &&
      drafts.some(
        (d) =>
          d !== current &&
          ["open", "checked"].includes(d.state) &&
          (Boolean(changes.library && Object.keys(changes.library).length) ||
            Boolean(d.changes.library && Object.keys(d.changes.library).length) ||
            [...affected(d.stageId, d.changes)].some((id) => wanted.has(id))),
      )
    )
      return { kind: "conflict", code: "draft_exists" };
    const draft: AgentDraft = current ?? {
      id: `draft-${++sequence}`,
      stageId: stage.id,
      state: "open",
      revision: 0,
      etag: "",
      base: view.version,
      baseEffective: true,
      changes: {},
      checkedDigest: null,
      checkResult: null,
      diff: {},
      sources: [],
    };
    if (action === "check") {
      const settings = stage.settings!;
      const prompt = changes.prompts?.[stage.id] ?? settings.prompt;
      const promptLength = Array.from(prompt).length;
      const token = changes.token_limit?.[stage.id] ?? settings.tokenLimit;
      const minutes = changes.minutes?.[stage.id] ?? settings.minutes;
      const skills = changes.skills?.[stage.id] ?? [];
      const order = changes.cli_order?.[stage.role];
      const distinct = (items: string[]) => new Set(items).size === items.length;
      const hasChanges = Object.entries(changes).some(([field, entries]) =>
        Object.entries(entries ?? {}).some(([, value]) => {
          const old: Record<string, unknown> = {
            prompts: settings.prompt,
            skills: settings.skills.filter((s) => s.enabled).map((s) => s.id),
            cli_order: settings.cliOrder,
            model_tier: settings.modelTier,
            token_limit: settings.tokenLimit,
            minutes: settings.minutes,
          };
          return JSON.stringify(value) !== JSON.stringify(old[field]);
        }),
      );
      const checks: {
        code: string;
        passed: boolean;
        value?: number | null;
        limit?: number | null;
        errorCode?: string;
      }[] = [
        {
          code: "prompt_length",
          passed: promptLength >= 1 && promptLength <= 6000,
          value: promptLength,
          limit: 6000,
        },
        {
          code: "prompt_outputs",
          passed: stage.readOnly.outputs
            .filter((o) => o.owner === "llm" && o.name !== "diff" && o.name !== "patch")
            .every((o) => typeof o.name === "string" && prompt.includes(o.name)),
        },
        { code: "prompt_secret", passed: !hasSecret(prompt) },
        {
          code: "token_limit",
          passed: token !== null && token >= 1000 && token <= 400000,
          value: token,
          limit: 400000,
        },
        { code: "minutes", passed: minutes >= 1 && minutes <= 180, value: minutes, limit: 180 },
        {
          code: "skills_available",
          passed:
            distinct(skills) &&
            skills.every((id) =>
              view.stages.some((s) => s.settings?.skills.some((skill) => skill.id === id && skill.available)),
            ),
        },
        {
          code: "cli_supported",
          passed:
            !order ||
            (order.length > 0 && distinct(order) && order.every((cli) => stage.limits?.clis.includes(cli))),
        },
        { code: "base_current", passed: draft.baseEffective && draft.base === view.version },
        { code: "has_changes", passed: hasChanges },
      ];
      const library = changes.library?.global;
      if (library) {
        const release = releases().find((item) => item.digest === library.library_digest);
        const knownStacks = release?.stacks ?? [];
        const validStages = new Set(libraryView(library, releases()).stages.map((stage) => stage.stage_id));
        const invalidLimit = library.stages.some(
          (item) =>
            !validStages.has(item.stage_id) ||
            item.foundation_tokens > 1200 ||
            item.stack_tokens > 3000 ||
            item.total_tokens > 10000 ||
            Math.min(item.foundation_tokens, item.stack_tokens, item.total_tokens) < 0,
        );
        const repeatedStage =
          new Set(library.stages.map((item) => item.stage_id)).size !== library.stages.length;
        const error =
          !release || release.state !== "approved"
            ? "missing"
            : release.reason
              ? "library_revoked"
              : library.cases_stacks.some((stack) => !knownStacks.includes(stack))
                ? "unknown_stack"
                : library.cases_stacks.length
                  ? "cases_not_proven"
                  : invalidLimit || repeatedStage
                    ? "invalid"
                    : null;
        checks.push({
          code: "library_available",
          passed: error === null,
          ...(error ? { errorCode: error } : {}),
        });
        if (!error) checks.push({ code: "library_budget", passed: true });
      }
      checks.splice(8, 0, { code: "builds", passed: checks.every((c) => c.passed) });
      const passed = checks.every((c) => c.passed);
      let hash = 2166136261;
      for (const char of JSON.stringify(changes)) hash = Math.imul(hash ^ char.charCodeAt(0), 16777619);
      draft.revision++;
      draft.etag = `"fixture-draft:${draft.id}:${draft.revision}"`;
      draft.state = passed ? "checked" : "open";
      draft.checkedDigest = passed ? (hash >>> 0).toString(16).padStart(8, "0").repeat(8) : null;
      draft.checkResult = { passed, checks };
      const result: DraftResult = { kind: "recorded", value: { id: draft.id, revision: draft.revision } };
      keys.set(input.key, { fingerprint, result });
      return structuredClone(result);
    }
    draft.revision++;
    draft.etag = `"fixture-draft:${draft.id}:${draft.revision}"`;
    draft.state = action === "discard" ? "discarded" : "open";
    draft.checkedDigest = null;
    draft.checkResult = null;
    if (input.changes) draft.changes = structuredClone(input.changes);
    if (action === "rebase") {
      draft.base = view.version;
      draft.baseEffective = true;
    }
    const diff: Record<string, Record<string, unknown>> = {};
    const settings = stage.settings;
    for (const [field, entries] of Object.entries(draft.changes)) {
      const oldValues: Record<string, unknown> = {
        prompts: settings?.prompt,
        skills: settings?.skills.filter((s) => s.enabled).map((s) => s.id),
        cli_order: settings?.cliOrder,
        model_tier: settings?.modelTier,
        token_limit: settings?.tokenLimit,
        minutes: settings?.minutes,
      };
      diff[field] = {};
      for (const [key, value] of Object.entries(entries ?? {})) {
        const previous = snapshotLibrary.get(draft.base);
        const old = field === "library" ? previous && libraryView(previous, releases()) : oldValues[field];
        diff[field][key] = {
          old: old ?? null,
          new:
            field === "library" && changes.library?.[key]
              ? libraryView(changes.library[key], releases())
              : value,
          ...(field === "prompts" ? { unified: promptDiff(String(old ?? null), String(value)) } : {}),
        };
      }
    }
    draft.diff = diff;
    if (!current) drafts.push(draft);
    const result: DraftResult = { kind: "recorded", value: { id: draft.id, revision: draft.revision } };
    keys.set(input.key, { fingerprint, result });
    return structuredClone(result);
  }
  type RegistryAnswer = Awaited<ReturnType<AgentManagementClient["agentRegistry"]>>;
  type History = Awaited<ReturnType<AgentActivationClient["agentHistory"]>>["value"]["items"];
  let initial: RegistryAnswer | undefined;
  const snapshots = new Map<string, RegistryAnswer>();
  const history: History = [];
  const snapshotLibrary = new Map<string, LibraryChange>();
  const activationKeys = new Map<string, { fingerprint: string; result: ActivationResult }>();
  async function initialize() {
    if (!initial) {
      initial = await registry();
      snapshots.set(initial.value.version, structuredClone(initial));
      history.push({
        revision: 0,
        version: initial.value.version,
        action: "activate",
        actorName: "Owner",
        reason: "Installed",
        time: "2026-12-24T00:00:00Z",
        unevaluated: null,
        shared: false,
        rollbackAvailable: true,
        libraryVersion: null,
        libraryRevoked: false,
      });
    }
  }
  async function activation(
    action: "activate" | "installed" | "rollback",
    input:
      | Parameters<AgentActivationClient["activateDraft"]>[0]
      | Parameters<AgentActivationClient["useInstalled"]>[0]
      | Parameters<AgentActivationClient["rollbackAgents"]>[0],
  ): Promise<ActivationResult> {
    await initialize();
    const fingerprint = JSON.stringify({ action, ...input, key: undefined });
    const prior = activationKeys.get(input.key);
    if (prior)
      return prior.fingerprint === fingerprint
        ? structuredClone(prior.result)
        : { kind: "conflict", code: "idempotency_conflict" };
    const current = await registry();
    let target: RegistryAnswer;
    let draft: AgentDraft | undefined;
    if (action === "activate" && "id" in input) {
      draft = drafts.find((d) => d.id === input.id);
      if (!draft) return { kind: "not_found" };
      if (
        draft.revision !== input.revision ||
        draft.etag !== input.etag ||
        draft.state !== "checked" ||
        draft.checkedDigest !== input.digest
      )
        return { kind: "stale", currentRevision: draft.revision };
      if (!draft.baseEffective || draft.base !== current.value.version)
        return { kind: "conflict", code: "base_changed" };
      if (input.share) return { kind: "conflict", code: "share_confirmation_stale" };
      if (input.pointerRevision !== current.value.pointerRevision)
        return { kind: "stale", currentRevision: current.value.pointerRevision };
      if (!input.confirmUnevaluated) return { kind: "conflict", code: "evaluation_missing" };
      // Kiểu trả về của máy chủ để lỏng `changes`; lệnh ghi đã kiểm dạng này trước khi lưu.
      const own = draft.changes.library?.global as LibraryChange | undefined;
      const library = own ?? snapshotLibrary.get(current.value.version);
      if (library) {
        const release = releases().find((item) => item.digest === library.library_digest);
        if (!release || release.state !== "approved") return { kind: "conflict", code: "library_missing" };
        if (release.reason) return { kind: "conflict", code: "library_revoked" };
        snapshotLibrary.set(input.digest, library);
      }
      target = structuredClone(current);
      target.value.version = input.digest;
      target.value.active = true;
      for (const stage of target.value.stages) {
        if (!stage.settings) continue;
        const c = draft.changes as DraftChanges,
          settings = stage.settings;
        const changed =
          c.prompts?.[stage.id] !== undefined ||
          c.skills?.[stage.id] !== undefined ||
          c.token_limit?.[stage.id] !== undefined ||
          c.minutes?.[stage.id] !== undefined ||
          c.cli_order?.[stage.role] !== undefined ||
          c.model_tier?.[stage.role] !== undefined;
        if (!changed) continue;
        settings.prompt = c.prompts?.[stage.id] ?? settings.prompt;
        if (c.skills?.[stage.id])
          settings.skills.forEach((skill) => {
            skill.enabled = c.skills![stage.id].includes(skill.id);
          });
        settings.cliOrder = c.cli_order?.[stage.role] ?? settings.cliOrder;
        settings.modelTier = c.model_tier?.[stage.role] ?? settings.modelTier;
        settings.tokenLimit = c.token_limit?.[stage.id] ?? settings.tokenLimit;
        settings.minutes = c.minutes?.[stage.id] ?? settings.minutes;
        stage.versionNumber = (stage.versionNumber ?? 0) + 1;
      }
    } else {
      if (input.pointerRevision !== current.value.pointerRevision || input.etag !== current.etag)
        return { kind: "stale", currentRevision: current.value.pointerRevision };
      if (action === "rollback" && "version" in input) {
        const old = snapshots.get(input.version);
        if (!old || input.version === current.value.version)
          return { kind: "conflict", code: "version_never_active" };
        const release = releases().find(
          (item) => item.digest === snapshotLibrary.get(input.version)?.library_digest,
        );
        if (snapshotLibrary.has(input.version) && (!release || release.state !== "approved"))
          return { kind: "conflict", code: "library_missing" };
        if (release?.reason === "rights") return { kind: "conflict", code: "library_revoked" };
        target = structuredClone(old);
      } else if ("discardEdits" in input) {
        if (current.value.version !== initial!.value.version && !input.discardEdits)
          return { kind: "conflict", code: "edited_version_active" };
        if (!input.confirmUnevaluated) return { kind: "conflict", code: "evaluation_missing" };
        target = structuredClone(initial!);
      } else return { kind: "result_unknown" };
    }
    const revision = current.value.pointerRevision + 1;
    target.value.pointerRevision = revision;
    target.etag = `"fixture:${revision}"`;
    snapshots.set(target.value.version, structuredClone(target));
    setRegistry?.(target);
    if (draft) {
      draft.state = "activated";
      draft.revision++;
      draft.etag = `"fixture-draft:${draft.id}:${draft.revision}"`;
    }
    history.unshift({
      revision,
      version: target.value.version,
      action: action === "rollback" ? "rollback" : "activate",
      actorName: "Owner",
      reason: input.reason,
      time: "2026-12-24T00:00:00Z",
      unevaluated: true,
      shared: false,
      rollbackAvailable: true,
      libraryVersion: null,
      libraryRevoked: false,
    });
    const result: ActivationResult = { kind: "recorded", value: { revision } };
    activationKeys.set(input.key, { fingerprint, result });
    return structuredClone(result);
  }
  return {
    async librarySnapshot() {
      await initialize();
      const change = snapshotLibrary.get((await registry()).value.version);
      const view = change ? libraryView(change, releases()) : null;
      return {
        policy:
          change && view
            ? {
                library_digest: change.library_digest,
                stages: view.stages,
                cases_stacks: change.cases_stacks,
                case_passages: 3,
                case_tokens: 2000,
              }
            : null,
        version: view?.version ?? null,
        pilotPassed: false,
        defaultStages: structuredClone(defaultLibraryStages),
      };
    },
    activateDraft: (input) => activation("activate", input),
    useInstalled: (input) => activation("installed", input),
    rollbackAgents: (input) => activation("rollback", input),
    async agentHistory(cursor) {
      await initialize();
      const start = cursor ? Number(cursor) : 0;
      const current = await registry();
      return {
        value: {
          items: structuredClone(
            history.slice(start, start + 50).map((item) => {
              const library = snapshotLibrary.get(item.version);
              const release = releases().find((r) => r.digest === library?.library_digest);
              return {
                ...item,
                libraryVersion: release?.version ?? null,
                libraryRevoked: release?.reason === "rights",
                rollbackAvailable: item.rollbackAvailable && release?.reason !== "rights",
              };
            }),
          ),
          nextCursor: start + 50 < history.length ? String(start + 50) : null,
        },
        etag: current.etag,
      };
    },
    async agentDrafts(cursor) {
      const viewVersion = (await registry()).value.version;
      const start = cursor ? Number(cursor) : 0;
      return {
        items: structuredClone(
          drafts
            .slice(start, start + 50)
            .map((draft) => ({ ...draft, baseEffective: draft.base === viewVersion })),
        ),
        nextCursor: start + 50 < drafts.length ? String(start + 50) : null,
      };
    },
    async agentDraft(id) {
      const draft = drafts.find((d) => d.id === id);
      if (!draft) throw new Error("not_found");
      return structuredClone({ ...draft, baseEffective: draft.base === (await registry()).value.version });
    },
    createDraft: (input) => command("create", input),
    editDraft: (input) => command("edit", input),
    discardDraft: (input) => command("discard", input),
    rebaseDraft: (input) => command("rebase", input),
    checkDraft: (input) => command("check", input),
  };
}
