import type {
  AgentDraftsClient,
  AgentManagementClient,
  AgentSuggestionsClient,
  DraftResult,
  Suggestion,
} from "../agent-management";

export function agentSuggestionsFixture(
  createDraft: AgentDraftsClient["createDraft"],
  registry: AgentManagementClient["agentRegistry"],
): AgentSuggestionsClient {
  const common = {
    revision: 1,
    etag: '"suggestion:1"',
    stage: "implement",
    role: "developer",
    evidence: [{ kind: "learn", id: "evidence", time: "2026-12-25T00:00:00Z" }],
    evidenceCount: 1,
    draftId: null,
  };
  const items: Suggestion[] = [
    {
      ...common,
      id: "learn",
      item: "prompt",
      change: { text: "Explain the verification evidence." },
      reason: "Make the handoff clearer.",
      state: "open",
      rejectCode: null,
      projectName: "Atlas",
    },
    {
      ...common,
      id: "statistics",
      item: "cli_order",
      change: {
        value: ["codex", "claude"],
        stats: { rule: "cli", risk: "med", sample: 24, passed: 11, otherSample: 12, otherPassed: 7 },
      },
      reason: null,
      state: "open",
      rejectCode: null,
      projectName: null,
      evidence: [{ ...common.evidence[0], kind: "statistics" }],
      evidenceCount: 24,
    },
    {
      ...common,
      id: "rejected",
      item: "prompt",
      change: { text: "Remove the approval step before writing code." },
      reason: null,
      state: "rejected",
      rejectCode: "protected",
      projectName: "Atlas",
    },
  ];
  const keys = new Map<string, { fingerprint: string; result: DraftResult }>();
  async function command(
    action: "draft" | "dismiss",
    input: Parameters<AgentSuggestionsClient["draftSuggestion"]>[0],
  ): Promise<DraftResult> {
    const fingerprint = JSON.stringify({ action, ...input, key: undefined });
    const previous = keys.get(input.key);
    if (previous)
      return previous.fingerprint === fingerprint
        ? structuredClone(previous.result)
        : { kind: "conflict", code: "idempotency_conflict" };
    const item = items.find((entry) => entry.id === input.id);
    if (!item) return { kind: "not_found" };
    if (item.revision !== input.revision || item.etag !== input.etag)
      return { kind: "stale", currentRevision: item.revision };
    if (item.state !== "open") return { kind: "conflict", code: `suggestion_${item.state}` };
    let result: DraftResult;
    if (action === "draft") {
      const stage = (await registry()).value.stages.find((s) => s.id === item.stage && s.settings);
      if (!stage?.settings) return { kind: "conflict", code: "suggestion_invalid" };
      const changes =
        item.item === "prompt"
          ? { prompts: { [stage.id]: `${stage.settings.prompt.trimEnd()}\n\n${item.change.text}` } }
          : { cli_order: { [stage.role]: item.change.value as ("claude" | "codex")[] } };
      result = await createDraft({ stageId: stage.id, changes, key: input.key });
      if (result.kind !== "recorded") return result;
      item.draftId = result.value.id;
    } else result = { kind: "recorded", value: { id: item.id, revision: item.revision + 1 } };
    item.state = action === "draft" ? "drafted" : "dismissed";
    item.revision++;
    item.etag = `"suggestion:${item.revision}"`;
    keys.set(input.key, { fingerprint, result });
    return structuredClone(result);
  }
  return {
    async agentSuggestions({ stage, cursor }) {
      const filtered = items.filter((i) => (!stage || i.stage === stage) && i.state !== "dismissed");
      const start = cursor ? Number(cursor) : 0;
      return {
        items: structuredClone(filtered.slice(start, start + 50)),
        nextCursor: start + 50 < filtered.length ? String(start + 50) : null,
      };
    },
    draftSuggestion: (input) => command("draft", input),
    dismissSuggestion: (input) => command("dismiss", input),
  };
}
