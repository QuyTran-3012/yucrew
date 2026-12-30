import { describe, expect, it, vi } from "vitest";
import { askManagerFixture } from "./ask-manager";

const input = {
  projectId: null,
  screen: "manager",
  kind: "chat" as const,
  language: "en" as const,
  text: "status",
  again: false,
  key: "one",
};
const draft = vi.fn(async () => ({ kind: "recorded" as const, value: { id: "draft", revision: 1 } }));
const follower = () => ({
  state: vi.fn(),
  block: vi.fn(),
  answer: vi.fn(),
  hidden: vi.fn(),
  closed: vi.fn(),
  lost: vi.fn(),
});
describe("Ask Manager fixture", () => {
  it("seeds history and streams a reusable answer idempotently", async () => {
    vi.useFakeTimers();
    const c = askManagerFixture(draft);
    const history = await c.askConversations({ projectId: null, cursor: null });
    expect(history.items).toHaveLength(2);
    expect((await c.askConversation(history.items[0].id))?.questions.some((q) => q.hidden)).toBe(true);
    const a = await c.startAsk(input);
    expect(await c.startAsk(input)).toEqual(a);
    if (a.kind !== "recorded") throw Error("missing question");
    const on = follower();
    c.followAsk(a.value.questionId, on);
    await vi.runAllTimersAsync();
    expect(on.state).toHaveBeenCalledWith({ state: "running", reason: null });
    expect(on.block).toHaveBeenCalled();
    expect(on.answer).toHaveBeenCalled();
    const b = await c.startAsk({ ...input, key: "two" });
    if (b.kind !== "recorded") throw Error("missing reuse");
    const reused = await c.askConversation(b.value.conversationId);
    expect(reused?.questions[0]).toMatchObject({ tokens: 0, reusedAt: expect.any(String) });
    vi.useRealTimers();
  });
  it("handles unavailable models while quick tables remain available", async () => {
    vi.useFakeTimers();
    for (const scenario of ["nokey", "quota"] as const) {
      const c = askManagerFixture(draft, scenario);
      const asked = await c.startAsk(input);
      if (asked.kind !== "recorded") throw Error("the server takes the question");
      const on = follower();
      c.followAsk(asked.value.questionId, on);
      await vi.runAllTimersAsync();
      const reason = scenario === "nokey" ? "no_account" : "budget_day";
      expect(on.state).toHaveBeenLastCalledWith({ state: "failed", reason });
      expect(
        (
          await c.quickAsk({
            projectId: null,
            conversationId: null,
            name: "today",
            language: "en",
            key: "quick",
          })
        ).kind,
      ).toBe("recorded");
    }
  });
  it("stops slow questions and suppresses callbacks after deletion", async () => {
    vi.useFakeTimers();
    const c = askManagerFixture(draft, "slow");
    const a = await c.startAsk(input);
    if (a.kind !== "recorded") throw Error();
    const on = follower();
    c.followAsk(a.value.questionId, on);
    await vi.runAllTimersAsync();
    expect(on.state).toHaveBeenCalledWith({ state: "running", reason: null });
    expect((await c.stopAsk({ questionId: a.value.questionId, key: "stop" })).kind).toBe("recorded");
    const b = await c.startAsk({ ...input, key: "next", again: true });
    if (b.kind !== "recorded") throw Error();
    const next = follower();
    c.followAsk(b.value.questionId, next);
    await c.deleteAsk({ conversationId: b.value.conversationId, key: "delete" });
    await vi.runAllTimersAsync();
    expect(await c.askConversation(b.value.conversationId)).toBeNull();
    expect(next.answer).not.toHaveBeenCalled();
    vi.useRealTimers();
  });
});

describe("additional fixture behavior", () => {
  it("reports provider failure and preserves the schedule", async () => {
    vi.useFakeTimers();
    const c = askManagerFixture(draft, "error");
    const a = await c.startAsk(input);
    if (a.kind !== "recorded") throw Error();
    const on = follower();
    c.followAsk(a.value.questionId, on);
    await vi.runAllTimersAsync();
    expect(on.state).toHaveBeenCalledWith({ state: "failed", reason: "provider_refused" });
    const schedule = await c.askSchedule(null);
    expect(schedule.value).toMatchObject({ enabled: false, minuteOfDay: 480 });
    expect(
      await c.saveAskSchedule({
        projectId: null,
        etag: schedule.etag,
        key: "schedule",
        revision: schedule.value.revision,
        enabled: true,
        minuteOfDay: 480,
        language: "en",
      }),
    ).toMatchObject({ kind: "recorded" });
    expect((await c.askSchedule(null)).value.enabled).toBe(true);
    vi.useRealTimers();
  });
  it("creates a registry draft and streams the different answer shapes", async () => {
    vi.useFakeTimers();
    const create = vi.fn(draft);
    const c = askManagerFixture(create);
    for (const text of ["table", "missing", "long"]) {
      const a = await c.startAsk({ ...input, text, key: text });
      if (a.kind !== "recorded") throw Error();
      const on = follower();
      c.followAsk(a.value.questionId, on);
      await vi.runAllTimersAsync();
      const q = (await c.askConversation(a.value.conversationId))?.questions[0];
      expect(q?.answer?.blocks.length).toBeGreaterThan(0);
      if (text === "table") expect(q?.answer?.blocks[0].kind).toBe("table");
      if (text === "missing") expect(q?.answer?.noSource).toBe(true);
      if (text === "long")
        expect(q?.answer?.blocks.some((b) => "text" in b && b.text.length > 300)).toBe(true);
    }
    const a = await c.startAsk({ ...input, screen: "registry:implement", kind: "draft", key: "draft" });
    if (a.kind !== "recorded") throw Error();
    c.followAsk(a.value.questionId, follower());
    await vi.runAllTimersAsync();
    expect(await c.useAskDraft({ questionId: a.value.questionId, block: 0, key: "use" })).toMatchObject({
      kind: "recorded",
    });
    expect(create).toHaveBeenCalledWith(expect.objectContaining({ stageId: "implement", key: "use" }));
    vi.useRealTimers();
  });
});

it("answers like the server: hidden, names, pages and what is never reused", async () => {
  vi.useFakeTimers();
  try {
    const c = askManagerFixture(draft, undefined, undefined, undefined, new Map([["p", "Project P"]]));
    const hidden = (await c.askConversations({ projectId: null, cursor: null })).items.find((v) => !v.title);
    const on = follower();
    c.followAsk(`${hidden?.id}-question`, on);
    await vi.runAllTimersAsync();
    expect(on.hidden).toHaveBeenCalledOnce();
    expect(on.answer).not.toHaveBeenCalled();
    await expect(c.askMarkdown(`${hidden?.id}-question`)).rejects.toMatchObject({ code: "not_found" });

    const report = { kind: "week", projectId: "p", requestKey: null, language: "vi" } as const;
    for (const key of ["r1", "r2"]) {
      const made = await c.createReport({ ...report, key });
      if (made.kind !== "recorded") throw Error();
      expect(made.value.state).toBe("queued");
      c.followAsk(made.value.questionId, follower());
      await vi.runAllTimersAsync();
    }
    for (let i = 0; i < 20; i++) await c.startAsk({ ...input, key: `page-${i}` });
    const first = await c.askConversations({ projectId: null, cursor: null });
    const second = await c.askConversations({ projectId: null, cursor: first.nextCursor });
    expect([first.items.length, second.items.length, second.nextCursor]).toEqual([20, 4, null]);
    const own = await c.askConversations({ projectId: "p", cursor: null });
    expect(own.items.map((v) => [v.title, v.projectName])).toEqual([
      ["Báo cáo tuần", "Project P"],
      ["Báo cáo tuần", "Project P"],
    ]);
  } finally {
    vi.useRealTimers();
  }
});

it("settles a pending sample call once", async () => {
  const c = askManagerFixture(draft, undefined, undefined, undefined, new Map([["p", "Project"]]));
  const page = await c.askCalls({ status: "pending", cursor: null });
  expect(page.items).toHaveLength(1);
  const input = { callId: page.items[0].id, actualTokens: 0, key: "settle" };
  expect((await c.resolveAskCall(input)).kind).toBe("recorded");
  expect((await c.resolveAskCall(input)).kind).toBe("recorded");
  expect((await c.askCalls({ status: "pending", cursor: null })).items).toHaveLength(0);
});

it("updates sample Cost after settling a held call", async () => {
  const { createHarness } = await import("./test-harness");
  const h = createHarness();
  const before = await h.client.usageSummary(h.projectId, { by: "day" });
  const page = await h.client.askCalls({ status: "pending", cursor: null });
  await h.client.resolveAskCall({ callId: page.items[0].id, actualTokens: 42, key: "cost" });
  const after = await h.client.usageSummary(h.projectId, { by: "day" });
  expect(after.total.spent).toBe((before.total.spent ?? 0) + 42);
});

it("counts the entire held amount when actual tokens are unknown", async () => {
  const c = askManagerFixture(draft);
  const call = (await c.askCalls({ status: "pending", cursor: null })).items[0];
  await c.resolveAskCall({ callId: call.id, actualTokens: null, key: "whole" });
  expect((await c.askCalls({ status: "settled", cursor: null })).items[0].spent).toBe(call.held);
});
