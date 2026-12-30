import { describe, expect, it, vi } from "vitest";
import { askManagerApi } from "./ask-manager-client";
import type { EventSourceLike } from "./event-stream";

function setup() {
  const request = vi.fn(
    async (_path: string, _init?: RequestInit) => (
      void _path,
      void _init,
      Response.json({ kind: "recorded", value: { questionId: "q", conversationId: "c", state: "queued" } })
    ),
  );
  const sources: FakeSource[] = [];
  const ended = vi.fn();
  const client = askManagerApi(
    { request, json: (r) => r.json(), token: async () => "csrf" },
    {
      origin: "",
      eventSource: () => {
        const s = new FakeSource();
        sources.push(s);
        return s;
      },
      onSessionEnded: ended,
    },
  );
  return { request, client, sources, ended };
}
class FakeSource implements EventSourceLike {
  readyState = 1;
  onopen = null;
  onerror: (() => void) | null = null;
  listeners: Record<string, (e: MessageEvent<string>) => void> = {};
  close = vi.fn();
  addEventListener(type: string, listener: (e: MessageEvent<string>) => void) {
    this.listeners[type] = listener;
  }
  emit(type: string, data: unknown) {
    this.listeners[type]?.({ type, data: JSON.stringify(data) } as MessageEvent<string>);
  }
}
describe("Ask Manager API", () => {
  it("sends every command with scoped URLs and guarded bodies", async () => {
    const { client, request } = setup();
    await client.startAsk({
      projectId: null,
      screen: "fleet",
      kind: "chat",
      text: "hello",
      language: "en",
      again: false,
      key: "k",
    });
    await client.askMore({
      conversationId: "a/b",
      kind: "chat",
      text: "hello",
      language: "en",
      again: true,
      key: "k",
    });
    await client.quickAsk({ name: "today", projectId: null, conversationId: null, language: "en", key: "k" });
    await client.createReport({ kind: "day", projectId: null, requestKey: null, language: "en", key: "k" });
    await client.stopAsk({ questionId: "q", key: "k" });
    await client.deleteAsk({ conversationId: "c", key: "k" });
    await client.useAskDraft({ questionId: "q", block: 2, key: "k" });
    await client.saveAskSchedule({
      projectId: "p",
      enabled: true,
      minuteOfDay: 10,
      language: "vi",
      revision: 1,
      etag: '"1"',
      key: "k",
    });
    expect(request.mock.calls.map(([path]) => path)).toEqual([
      "/api/v1/ask-manager/conversations",
      "/api/v1/ask-manager/conversations/a%2Fb/questions",
      "/api/v1/ask-manager/quick",
      "/api/v1/ask-manager/reports",
      "/api/v1/ask-manager/questions/q/cancel",
      "/api/v1/ask-manager/conversations/c",
      "/api/v1/ask-manager/questions/q/draft",
      "/api/v1/ask-manager/report-schedule?projectId=p",
    ]);
    expect(request.mock.calls.map(([, init]) => init?.method)).toEqual([
      "POST",
      "POST",
      "POST",
      "POST",
      "POST",
      "DELETE",
      "POST",
      "PUT",
    ]);
    for (const [, init] of request.mock.calls)
      expect(init?.headers).toMatchObject({ "Idempotency-Key": "k", "X-CSRF-Token": "csrf" });
    expect(JSON.parse(request.mock.calls[0][1]!.body as string)).toEqual({
      projectId: null,
      screen: "fleet",
      kind: "chat",
      text: "hello",
      language: "en",
      again: false,
    });
    expect(request.mock.calls.map(([, init]) => JSON.parse(init!.body as string))).toEqual([
      { projectId: null, screen: "fleet", kind: "chat", text: "hello", language: "en", again: false },
      { kind: "chat", text: "hello", language: "en", again: true },
      { name: "today", projectId: null, conversationId: null, language: "en" },
      { kind: "day", projectId: null, requestKey: null, language: "en" },
      {},
      {},
      { block: 2 },
      { enabled: true, minuteOfDay: 10, language: "vi", revision: 1 },
    ]);
    expect(request.mock.calls[7][1]?.headers).toMatchObject({ "If-Match": '"1"' });
  });
  it("reconnects after loss and stops on terminal events", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    const { client, sources, ended } = setup();
    const on = {
      state: vi.fn(),
      block: vi.fn(),
      answer: vi.fn(),
      hidden: vi.fn(),
      closed: vi.fn(),
      lost: vi.fn(),
    };
    const stop = client.followAsk("q", on);
    sources[0].emit("state", { state: "done", reason: null });
    sources[0].emit("block", { index: 0, block: { kind: "open", route: null } });
    sources[0].onerror?.();
    expect(on.lost).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1000);
    sources[1].emit("block", { index: 0, block: { kind: "open", route: null } });
    expect(on.block).toHaveBeenCalledTimes(2);
    sources[1].emit("closed", { reason: "session_ended" });
    expect(on.closed).toHaveBeenCalledOnce();
    expect(ended).toHaveBeenCalledOnce();
    stop();
    await vi.advanceTimersByTimeAsync(30000);
    expect(sources).toHaveLength(2);
    vi.useRealTimers();
  });
});

it("reads scoped resources and protects markdown filenames", async () => {
  const { client, request } = setup();
  request
    .mockResolvedValueOnce(Response.json({}))
    .mockResolvedValueOnce(Response.json({ items: [], nextCursor: null }))
    .mockResolvedValueOnce(new Response(null, { status: 404 }))
    .mockResolvedValueOnce(
      new Response("report", {
        headers: { "Content-Disposition": 'attachment; filename="ask-manager-day-2026-12-27.md"' },
      }),
    )
    .mockResolvedValueOnce(
      new Response("report", { headers: { "Content-Disposition": 'attachment; filename="../../bad.md"' } }),
    )
    .mockResolvedValueOnce(Response.json({ revision: 0 }, { headers: { ETag: '"v"' } }));
  await client.askState();
  await client.askConversations({ projectId: "a/b", cursor: "next" });
  expect(await client.askConversation("missing")).toBeNull();
  expect(await client.askMarkdown("q")).toEqual({ name: "ask-manager-day-2026-12-27.md", text: "report" });
  expect((await client.askMarkdown("q")).name).toBe("ask-manager.md");
  expect(await client.askSchedule(null)).toEqual({ value: { revision: 0 }, etag: '"v"' });
  expect(request.mock.calls[1][0]).toBe("/api/v1/ask-manager/conversations?projectId=a%2Fb&cursor=next");
});

it("preserves errors and uncertain write outcomes", async () => {
  const { client, request } = setup();
  const input = { questionId: "q", key: "k" };
  for (const [status, body, expected] of [
    [404, {}, { kind: "not_found" }],
    [409, { kind: "conflict", code: "busy" }, { kind: "conflict", code: "busy" }],
    [403, { code: "owner_required" }, { kind: "refused", code: "owner_required" }],
    [409, { code: "question_open" }, { kind: "conflict", code: "question_open" }],
    [503, { code: "down" }, { kind: "result_unknown" }],
    [422, { code: "invalid" }, { kind: "refused", code: "invalid" }],
    [429, { code: "limited" }, { kind: "refused", code: "limited" }],
    [200, { kind: "stale", current_revision: 2 }, { kind: "stale", currentRevision: 2 }],
  ] as const) {
    request.mockResolvedValueOnce(Response.json(body, { status }));
    expect(await client.stopAsk(input)).toEqual(expected);
  }
  request.mockRejectedValueOnce(new Error("private text"));
  expect(await client.stopAsk(input)).toEqual({ kind: "result_unknown" });
});

it("handles all stream endings, malformed messages and retry delays", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  try {
    const { client, sources } = setup();
    const calls: string[] = [];
    const on = {
      state: vi.fn(() => calls.push("state")),
      block: vi.fn(() => calls.push("block")),
      answer: vi.fn(() => calls.push("answer")),
      hidden: vi.fn(() => calls.push("hidden")),
      closed: vi.fn(),
      lost: vi.fn(() => calls.push("lost")),
    };
    const stop = client.followAsk("q", on);
    sources[0].emit("state", { state: "done", reason: null });
    sources[0].emit("block", { index: 0, block: { kind: "open", route: null } });
    sources[0].emit("block", { index: "bad" });
    for (const [index, delay] of [1000, 2000, 5000, 10000, 30000].entries()) {
      await vi.advanceTimersByTimeAsync(delay - 1);
      expect(sources).toHaveLength(index + 1);
      await vi.advanceTimersByTimeAsync(1);
      expect(sources).toHaveLength(index + 2);
      sources[index + 1].onerror?.();
    }
    expect(calls.slice(0, 3)).toEqual(["state", "block", "lost"]);
    stop();
    await vi.advanceTimersByTimeAsync(30000);
    expect(sources).toHaveLength(6);
    client.followAsk("q", on);
    sources[6].emit("answer", { id: "q", state: "done" });
    sources[6].onerror?.();
    expect(on.answer).toHaveBeenCalledOnce();
    client.followAsk("q", on);
    sources[7].emit("hidden", { id: "q" });
    expect(on.hidden).toHaveBeenCalledOnce();
    client.followAsk("q", on);
    sources[8].emit("state", { state: "failed", reason: "failed" });
    sources[8].onerror?.();
    expect(on.state).toHaveBeenCalledTimes(2);
  } finally {
    vi.useRealTimers();
  }
});

it.each([
  [409, "not_found"],
  [404, "not_found"],
  [500, "response_lost"],
])("tells a withdrawn answer from a lost response: %i", async (status, code) => {
  const { client, request } = setup();
  request.mockResolvedValueOnce(Response.json({}, { status }));
  await expect(client.askMarkdown("q")).rejects.toMatchObject({ code });
});

it("lists pending calls and resolves with an idempotency key", async () => {
  const { client, request } = setup();
  request.mockResolvedValueOnce(Response.json({ items: [], nextCursor: null }));
  expect(await client.askCalls({ status: "pending", cursor: "next" })).toEqual({
    items: [],
    nextCursor: null,
  });
  await client.resolveAskCall({ callId: "a/b", actualTokens: 0, key: "k" });
  expect(request.mock.calls[0][0]).toBe("/api/v1/ask-manager/calls?status=pending&cursor=next");
  expect(request.mock.calls[1][0]).toBe("/api/v1/ask-manager/calls/a%2Fb/resolve");
  expect(request.mock.calls[1][1]?.headers).toMatchObject({ "Idempotency-Key": "k" });
  expect(JSON.parse(request.mock.calls[1][1]!.body as string)).toEqual({ actualTokens: 0 });
});
