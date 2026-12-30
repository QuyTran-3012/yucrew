import { expect, it, vi } from "vitest";
import { createApiClient } from "./api-client";

it("sends activation commands and reads history with its etag", async () => {
  const calls: [string, RequestInit | undefined][] = [];
  const fetcher = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
    const url = new URL(String(input));
    if (url.pathname.endsWith("/session")) return Response.json({ csrfToken: "csrf" });
    calls.push([url.pathname + url.search, init]);
    return init?.method === "POST"
      ? Response.json({ kind: "recorded", value: { revision: 1 } })
      : Response.json({ items: [], nextCursor: null }, { headers: { ETag: '"e"' } });
  });
  const client = createApiClient({
    origin: "http://localhost",
    fetch: fetcher,
    online: () => true,
    eventSource: () => {
      throw Error();
    },
  });
  expect(await client.agentHistory("a b")).toEqual({ value: { items: [], nextCursor: null }, etag: '"e"' });
  expect(
    await client.activateDraft({
      id: "a/b",
      digest: "d",
      reason: "r",
      revision: 2,
      pointerRevision: 0,
      etag: '"d"',
      confirmUnevaluated: true,
      share: null,
      key: "k",
    }),
  ).toEqual({ kind: "recorded", value: { revision: 1 } });
  await client.useInstalled({
    reason: "r",
    pointerRevision: 1,
    etag: '"e"',
    confirmUnevaluated: true,
    discardEdits: true,
    key: "i",
  });
  await client.rollbackAgents({ version: "v", reason: "r", pointerRevision: 1, etag: '"e"', key: "b" });
  expect(calls.map(([p]) => p)).toEqual([
    "/api/v1/agent-registry/history?cursor=a+b",
    "/api/v1/agent-drafts/a%2Fb/activate",
    "/api/v1/agent-registry/use-installed",
    "/api/v1/agent-registry/rollback",
  ]);
  expect(calls.slice(1).map(([, i]) => JSON.parse(String(i?.body)))).toEqual([
    { digest: "d", reason: "r", revision: 2, pointerRevision: 0, confirmUnevaluated: true, share: null },
    { reason: "r", pointerRevision: 1, confirmUnevaluated: true, discardEdits: true },
    { version: "v", reason: "r", pointerRevision: 1 },
  ]);
  expect(calls.slice(1).map(([, i]) => i?.headers)).toEqual([
    expect.objectContaining({ "If-Match": '"d"', "Idempotency-Key": "k", "X-CSRF-Token": "csrf" }),
    expect.objectContaining({ "If-Match": '"e"', "Idempotency-Key": "i" }),
    expect.objectContaining({ "If-Match": '"e"', "Idempotency-Key": "b" }),
  ]);
});

it("preserves command outcomes", async () => {
  let answer: Response | Error = Response.json({});
  const client = createApiClient({
    origin: "http://localhost",
    fetch: vi.fn<typeof fetch>().mockImplementation(async (input) => {
      if (new URL(String(input)).pathname.endsWith("/session")) return Response.json({ csrfToken: "csrf" });
      if (answer instanceof Error) throw answer;
      return answer.clone();
    }),
    online: () => true,
    eventSource: () => {
      throw Error();
    },
  });
  const input = { version: "v", reason: "r", pointerRevision: 1, etag: '"e"', key: "k" };
  const cases: [Response | Error, unknown][] = [
    [
      Response.json({ kind: "stale", current_revision: 4 }, { status: 412 }),
      { kind: "stale", currentRevision: 4 },
    ],
    [
      Response.json({ kind: "conflict", code: "evaluation_missing" }, { status: 409 }),
      { kind: "conflict", code: "evaluation_missing" },
    ],
    [
      Response.json({ code: "invalid_request" }, { status: 422 }),
      { kind: "refused", code: "invalid_request" },
    ],
    [Response.json({}, { status: 404 }), { kind: "not_found" }],
    [new Error("offline"), { kind: "result_unknown" }],
  ];
  for (const [response, expected] of cases) {
    answer = response;
    expect(await client.rollbackAgents(input)).toEqual(expected);
  }
});
