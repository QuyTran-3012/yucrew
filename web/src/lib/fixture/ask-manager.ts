import { apiError } from "../api/errors";
import type { AgentDraftsClient, AgentManagementClient } from "../agent-management";
import type {
  AskBlock,
  AskConversation,
  AskFollower,
  AskManagerClient,
  AskQuestion,
  Asked,
} from "../ask-manager";

type Scenario = "nokey" | "quota" | "error" | "slow";
type Timer = (callback: () => void) => () => void;
const delay: Timer = (callback) => {
  const id = setTimeout(callback, 30);
  return () => clearTimeout(id);
};
const now = () => new Date().toISOString();
const quickNames = {
  cost_week: { en: "Cost this week", vi: "Chi phí tuần này" },
  running: { en: "Running requests", vi: "Request đang chạy" },
  waiting: { en: "Waiting for owner", vi: "Đang chờ chủ dự án" },
  today: { en: "Decisions today", vi: "Quyết định hôm nay" },
};
const reportNames = {
  day: { en: "Daily report", vi: "Báo cáo ngày" },
  week: { en: "Weekly report", vi: "Báo cáo tuần" },
};

export function askManagerFixture(
  createDraft: AgentDraftsClient["createDraft"],
  scenario?: Scenario,
  timer: Timer = delay,
  registry?: AgentManagementClient["agentRegistry"],
  names: ReadonlyMap<string, string> = new Map(),
): AskManagerClient {
  if (!scenario && typeof window !== "undefined") {
    const value = new URLSearchParams(window.location.search).get("ask");
    if (value === "nokey" || value === "quota" || value === "error" || value === "slow") scenario = value;
  }
  let serial = 0;
  let pending = true;
  const call = {
    id: "sample-ask-call",
    createdAt: "2026-12-23T08:00:00Z",
    sentAt: "2026-12-23T08:00:00Z",
    pendingSince: "2026-12-23T08:00:00Z",
    model: "sample",
    kind: "chat",
    projectIds: [...names.keys()].slice(0, 1),
    held: 100,
    reserved: 100,
    spent: 0,
  };
  const conversations: AskConversation[] = [];
  const followers = new Map<string, Set<AskFollower>>();
  const keys = new Map<string, { fingerprint: string; result: unknown }>();
  const schedules = new Map<
    string | null,
    { value: Awaited<ReturnType<AskManagerClient["askSchedule"]>>["value"]; etag: string }
  >();
  const seed = (id: string, hidden: boolean): AskConversation => ({
    id,
    projectId: null,
    projectName: null,
    screen: "manager",
    title: hidden ? null : "Project status",
    createdAt: "2026-12-25T08:00:00Z",
    updatedAt: "2026-12-26T08:00:00Z",
    questions: [
      {
        id: `${id}-question`,
        position: 1,
        kind: "chat",
        language: "en",
        text: hidden ? null : "Project status",
        state: "done",
        reason: null,
        hidden,
        answer: hidden ? null : answer("status", "chat"),
        createdAt: "2026-12-25T08:00:00Z",
        endedAt: "2026-12-25T08:01:00Z",
        model: "sample",
        tokens: 120,
        reusedAt: null,
      },
    ],
  });
  conversations.push(seed("history-hidden", true), seed("history-status", false));
  function locate(id: string) {
    for (const c of conversations) {
      const q = c.questions.find((v) => v.id === id);
      if (q) return { c, q };
    }
    return null;
  }
  function command<T>(key: string, data: unknown, action: () => T): T {
    const fingerprint = JSON.stringify(data),
      old = keys.get(key);
    if (old)
      return (
        old.fingerprint === fingerprint
          ? structuredClone(old.result)
          : { kind: "conflict", code: "idempotency_conflict" }
      ) as T;
    const result = action();
    keys.set(key, { fingerprint, result: structuredClone(result) });
    return result;
  }
  function add(
    c: AskConversation,
    input: { text: string; kind: string; language: string; again: boolean },
    quick = false,
  ): Asked {
    const previous =
      !input.again &&
      ["chat", "explain"].includes(input.kind) &&
      !c.questions.length &&
      conversations
        .filter((v) => v.projectId === c.projectId)
        .flatMap((v) => v.questions)
        .find(
          (q) =>
            q.text === input.text &&
            q.kind === input.kind &&
            q.language === input.language &&
            q.state === "done" &&
            !q.hidden &&
            q.answer,
        );
    const time = now();
    const q: AskQuestion = {
      id: `question-${++serial}`,
      position: c.questions.length + 1,
      text: input.text,
      kind: input.kind,
      language: input.language,
      state: previous || quick ? "done" : "queued",
      reason: null,
      hidden: false,
      answer: previous ? structuredClone(previous.answer) : quick ? answer("table", "chat") : null,
      createdAt: time,
      endedAt: previous || quick ? time : null,
      model: previous || quick ? null : "sample",
      tokens: previous || quick ? 0 : null,
      reusedAt: previous ? (previous.answer?.asOf ?? time) : null,
    };
    c.questions.push(q);
    c.updatedAt = time;
    return { conversationId: c.id, questionId: q.id, state: q.state };
  }
  function create(projectId: string | null, screen: string, title: string): AskConversation {
    const time = now();
    const c: AskConversation = {
      id: `conversation-${++serial}`,
      projectId,
      projectName: projectId ? (names.get(projectId) ?? null) : null,
      screen,
      title,
      createdAt: time,
      updatedAt: time,
      questions: [],
    };
    conversations.unshift(c);
    return c;
  }
  // Như máy chủ: câu vẫn được nhận rồi kết thúc với lý do này.
  const blocked = () => (scenario === "nokey" ? "no_account" : scenario === "quota" ? "budget_day" : null);
  function emit(id: string, fn: (on: AskFollower) => void) {
    followers.get(id)?.forEach(fn);
  }
  return {
    async askCalls({ status, cursor }) {
      return {
        items: status === (pending ? "pending" : "settled") && !cursor ? [structuredClone(call)] : [],
        nextCursor: null,
      };
    },
    async resolveAskCall({ callId, actualTokens, key }) {
      return command(key, ["resolve", callId, actualTokens], () => {
        if (callId !== call.id || !pending)
          return { kind: "blocked" as const, reasons: ["project_unavailable" as const] };
        if (actualTokens !== null && (!Number.isSafeInteger(actualTokens) || actualTokens < 0))
          return { kind: "blocked" as const, reasons: ["project_unavailable" as const] };
        pending = false;
        call.spent = actualTokens ?? call.held;
        call.held = 0;
        return { kind: "recorded" as const, value: {} };
      });
    },
    async askState() {
      const tier = {
        ready: scenario !== "nokey",
        code: scenario === "nokey" ? "no_account" : null,
        returnsAt: null,
      };
      return {
        cheap: tier,
        strong: { ...tier },
        fund: { limit: 200000, used: scenario === "quota" ? 200000 : 0, held: 0 },
      };
    },
    async askConversations({ projectId, cursor }) {
      const start = Number(cursor ?? 0);
      const all = conversations
        .filter((c) => projectId === null || c.projectId === projectId)
        .sort((a, b) => b.updatedAt.localeCompare(a.updatedAt));
      const items = all
        .slice(start, start + 20)
        .map(({ questions, ...c }) => ({ ...c, state: questions.at(-1)?.state ?? null }));
      return structuredClone({ items, nextCursor: all.length > start + 20 ? String(start + 20) : null });
    },
    async askConversation(id) {
      return structuredClone(conversations.find((c) => c.id === id) ?? null);
    },
    async startAsk({ key, ...input }) {
      return command(key, ["start", input], () => {
        return {
          kind: "recorded" as const,
          value: add(create(input.projectId, input.screen, input.text), input),
        };
      });
    },
    async askMore({ key, conversationId, ...input }) {
      return command(key, ["more", conversationId, input], () => {
        const c = conversations.find((v) => v.id === conversationId);
        if (!c) return { kind: "not_found" as const };
        return { kind: "recorded" as const, value: add(c, input) };
      });
    },
    async quickAsk({ key, ...input }) {
      return command(key, ["quick", input], () => {
        const label = quickNames[input.name][input.language];
        const c = input.conversationId
          ? conversations.find((v) => v.id === input.conversationId)
          : create(input.projectId, "manager", label);
        if (!c) return { kind: "not_found" as const };
        return {
          kind: "recorded" as const,
          value: add(c, { text: label, kind: "quick", language: input.language, again: true }, true),
        };
      });
    },
    async createReport({ key, ...input }) {
      return command(key, ["report", input], () => {
        const reportName =
          input.kind === "request"
            ? `${input.language === "vi" ? "Báo cáo" : "Report for"} ${input.requestKey}`
            : reportNames[input.kind][input.language];
        return {
          kind: "recorded" as const,
          value: add(create(input.projectId, "manager", reportName), {
            text: reportName,
            kind: "report",
            language: input.language,
            again: false,
          }),
        };
      });
    },
    async stopAsk({ key, questionId }) {
      return command(key, ["stop", questionId], () => {
        const found = locate(questionId);
        if (!found) return { kind: "not_found" as const };
        if (["queued", "running"].includes(found.q.state)) {
          found.q.state = "cancelled";
          found.q.endedAt = now();
          emit(questionId, (on) => on.state({ state: "cancelled", reason: null }));
        }
        return { kind: "recorded" as const, value: { questionId, state: found.q.state } };
      });
    },
    async deleteAsk({ key, conversationId }) {
      return command(key, ["delete", conversationId], () => {
        const index = conversations.findIndex((c) => c.id === conversationId);
        if (index < 0) return { kind: "not_found" as const };
        const [c] = conversations.splice(index, 1);
        c.questions.forEach((q) => {
          emit(q.id, (on) => on.hidden());
          followers.delete(q.id);
        });
        return { kind: "recorded" as const, value: { conversationId } };
      });
    },
    async useAskDraft({ questionId, block, key }) {
      const found = locate(questionId);
      const value = found?.q.answer?.blocks[block];
      if (!found || !value || value.kind !== "draft") return { kind: "not_found" };
      const stages = registry ? (await registry()).value.stages.filter((stage) => stage.settings) : [];
      const stageId = found.c.screen.replace(/^registry:/, "");
      if (registry && !stages.some((stage) => stage.id === stageId)) return { kind: "not_found" };
      return createDraft({ stageId, changes: { prompts: { [stageId]: value.text } }, key });
    },
    async askMarkdown(id) {
      const q = locate(id)?.q;
      if (!q?.answer || q.hidden) throw apiError("not_found");
      return {
        name: `ask-manager-${q.kind}-${q.createdAt.slice(0, 10)}.md`,
        text: q.answer.blocks
          .map((b) => ("text" in b ? b.text : ""))
          .filter(Boolean)
          .join("\n\n"),
      };
    },
    async askSchedule(projectId) {
      return structuredClone(
        schedules.get(projectId) ?? {
          value: {
            enabled: false,
            minuteOfDay: 480,
            language: "en",
            revision: 0,
            timezone: "Asia/Ho_Chi_Minh",
          },
          etag: null,
        },
      );
    },
    async saveAskSchedule({ projectId, etag, key, ...body }) {
      return command(key, ["schedule", projectId, etag, body], () => {
        const current = schedules.get(projectId);
        const revision = current?.value.revision ?? 0;
        if (body.revision !== revision || etag !== (current?.etag ?? null))
          return { kind: "stale" as const, currentRevision: revision };
        const next = revision + 1;
        schedules.set(projectId, {
          value: { ...body, revision: next, timezone: "Asia/Ho_Chi_Minh" },
          etag: `"schedule:${next}"`,
        });
        return { kind: "recorded" as const, value: { revision: next } };
      });
    },
    followAsk(id, on) {
      let active = true;
      let cancel = () => {};
      const set = followers.get(id) ?? new Set<AskFollower>();
      set.add(on);
      followers.set(id, set);
      const step = (fn: () => void) => {
        cancel = timer(() => {
          if (active && locate(id)) fn();
        });
      };
      const found = locate(id);
      if (!found) {
        cancel = timer(() => {
          if (active) on.hidden();
        });
      } else if (found.q.hidden) step(() => on.hidden());
      else if (found.q.state === "done") step(() => on.answer(structuredClone(found.q)));
      else if (found.q.state === "queued" || found.q.state === "running")
        step(() => {
          const q = found.q;
          if (q.state === "cancelled") return;
          q.state = "running";
          on.state({ state: "running", reason: null });
          if (scenario === "slow") return;
          step(() => {
            if (q.state !== "running") return;
            const reason = blocked() ?? (scenario === "error" ? "provider_refused" : null);
            if (reason) {
              q.state = "failed";
              q.reason = reason;
              q.endedAt = now();
              on.state({ state: q.state, reason: q.reason });
              return;
            }
            const result = answer(q.text ?? "", q.kind);
            let index = 0;
            const next = () => {
              if (q.state !== "running") return;
              if (index < result.blocks.length) {
                on.block(index, structuredClone(result.blocks[index]));
                index++;
                step(next);
              } else {
                q.answer = result;
                q.state = "done";
                q.tokens = 120;
                q.endedAt = now();
                on.answer(structuredClone(q));
              }
            };
            next();
          });
        });
      else step(() => on.state({ state: found.q.state, reason: found.q.reason }));
      return () => {
        active = false;
        cancel();
        set.delete(on);
      };
    },
  };
}
function answer(text: string, kind: string): NonNullable<AskQuestion["answer"]> {
  const stamp = now();
  const source = {
    kind: "request",
    requestKey: "REQ-071",
    route: "/requests/REQ-071",
    runNumber: null,
    title: "Atlas request",
  };
  let blocks: AskBlock[];
  let sources = [source, { ...source, kind: "run", title: "Atlas run" }];
  const results = [
    {
      name: "sample",
      asOf: stamp,
      columns: ["key", "status"],
      labels: ["Request", "Status"],
      rows: [["REQ-071", "available"]],
      text: null,
      more: false,
    },
  ];
  if (kind === "draft") {
    blocks = [
      {
        kind: "draft",
        text: "Review the request, verify the evidence, and document the handoff.",
        reason: null,
      },
    ];
    sources = [];
  } else if (kind === "report") {
    blocks = [
      { kind: "finding", text: "Atlas has request REQ-071.", sources: [0] },
      { kind: "table", title: "Requests", result: 0 },
    ];
  } else if (/table|cost|today|running|waiting/i.test(text))
    blocks = [{ kind: "table", title: "Atlas", result: 0 }];
  else if (/no source|missing/i.test(text)) {
    blocks = [{ kind: "finding", text: "No data is available for this question.", sources: [] }];
    sources = [];
  } else {
    blocks = [
      { kind: "finding", text: "Atlas has request REQ-071.", sources: [0, 1] },
      {
        kind: "maybe",
        text: /long/i.test(text)
          ? "The available evidence does not establish a cause. Review the request and its run before deciding what to do next.".repeat(
              8,
            )
          : "The cause is not yet known.",
        sources: [],
      },
      { kind: "open", route: source.route },
    ];
  }
  return { asOf: stamp, blocks, noSource: sources.length === 0, results, sources };
}
