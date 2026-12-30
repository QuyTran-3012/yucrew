import { expect, it, vi } from "vitest";
import { createApiClient } from "./api-client";

it("sends draft commands with caller keys, revisions and CSRF", async () => {
  const calls: [string, RequestInit | undefined][] = [];
  const fetcher = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
    const path = new URL(String(input)).pathname;
    if (path.endsWith("/session")) return Response.json({ csrfToken: "csrf" });
    calls.push([path, init]);
    return Response.json({ kind: "recorded", value: { id: "d", revision: 1 } });
  });
  const client = createApiClient({
    origin: "http://localhost",
    fetch: fetcher,
    online: () => true,
    eventSource: () => {
      throw Error();
    },
  });
  await client.createDraft({ stageId: "s", changes: {}, key: "k" });
  await client.editDraft({ id: "d", changes: {}, revision: 1, etag: '"e"', key: "k2" });
  await client.discardDraft({ id: "d", revision: 1, etag: '"e"', key: "k3" });
  await client.rebaseDraft({ id: "d", revision: 1, etag: '"e"', key: "k4" });
  expect(calls.map(([p]) => p)).toEqual([
    "/api/v1/agent-drafts",
    "/api/v1/agent-drafts/d",
    "/api/v1/agent-drafts/d/discard",
    "/api/v1/agent-drafts/d/rebase",
  ]);
  expect(calls.map(([, i]) => JSON.parse(String(i?.body)))).toEqual([
    { stageId: "s", changes: {} },
    { changes: {}, revision: 1 },
    { revision: 1 },
    { revision: 1 },
  ]);
  for (const [, init] of calls) expect(init?.method).toBe("POST");
  expect(calls.map(([, i]) => i?.headers)).toEqual([
    expect.objectContaining({ "Idempotency-Key": "k", "X-CSRF-Token": "csrf" }),
    ...["k2", "k3", "k4"].map((key) =>
      expect.objectContaining({ "Idempotency-Key": key, "If-Match": '"e"', "X-CSRF-Token": "csrf" }),
    ),
  ]);
});

it("reads paths and maps every command outcome", async () => {
  let answer: Response | Error = Response.json({ items: [], nextCursor: null });
  const paths: string[] = [];
  const fetcher = vi.fn<typeof fetch>().mockImplementation(async (input) => {
    const url = new URL(String(input));
    if (url.pathname.endsWith("/session")) return Response.json({ csrfToken: "csrf" });
    paths.push(url.pathname + url.search);
    if (answer instanceof Error) throw answer;
    return answer.clone();
  });
  const client = createApiClient({
    origin: "http://localhost",
    fetch: fetcher,
    online: () => true,
    eventSource: () => {
      throw Error();
    },
  });
  await client.agentDrafts("a b");
  answer = Response.json({ id: "d" });
  await client.agentDraft("a/b");
  expect(paths).toEqual(["/api/v1/agent-drafts?cursor=a+b", "/api/v1/agent-drafts/a%2Fb"]);
  const input = { stageId: "s", changes: {}, key: "k" };
  const cases: [Response | Error, unknown][] = [
    [
      Response.json({ kind: "recorded", value: { id: "d", revision: 1 } }),
      { kind: "recorded", value: { id: "d", revision: 1 } },
    ],
    [
      Response.json({ kind: "stale", current_revision: 3 }, { status: 412 }),
      { kind: "stale", currentRevision: 3 },
    ],
    ...["draft_exists", "draft_closed", "idempotency_conflict"].map((code): [Response, unknown] => [
      Response.json({ kind: "conflict", code }, { status: 409 }),
      { kind: "conflict", code },
    ]),
    ...["prompt_secret", "invalid_request"].map((code): [Response, unknown] => [
      Response.json({ code }, { status: 422 }),
      { kind: "refused", code },
    ]),
    [Response.json({ code: "not_found" }, { status: 404 }), { kind: "not_found" }],
    [new Error("network"), { kind: "result_unknown" }],
  ];
  for (const [response, expected] of cases) {
    answer = response;
    expect(await client.createDraft(input)).toEqual(expected);
  }
});

it("checks a draft with its revision and etag", async () => {
  const fetcher = vi
    .fn<typeof fetch>()
    .mockImplementation(async (input) =>
      new URL(String(input)).pathname.endsWith("/session")
        ? Response.json({ csrfToken: "csrf" })
        : Response.json({ kind: "recorded", value: { id: "d", revision: 2 } }),
    );
  const client = createApiClient({
    origin: "http://localhost",
    fetch: fetcher,
    online: () => true,
    eventSource: () => {
      throw Error();
    },
  });
  await client.checkDraft({ id: "d", revision: 1, etag: '"e"', key: "check-key" });
  const [url, init] = fetcher.mock.calls.at(-1)!;
  expect(new URL(String(url)).pathname).toBe("/api/v1/agent-drafts/d/check");
  expect(JSON.parse(String(init?.body))).toEqual({ revision: 1 });
  expect(init?.headers).toEqual(
    expect.objectContaining({ "If-Match": '"e"', "Idempotency-Key": "check-key" }),
  );
});
