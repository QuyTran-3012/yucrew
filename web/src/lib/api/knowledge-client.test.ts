import { describe, expect, it, vi } from "vitest";
import type { KnowledgeAction } from "../studio-client";
import { createApiClient } from "./api-client";

const seen = {
  scope: "p 1" as string | null,
  id: "v1",
  revision: 3,
  digest: "a".repeat(64),
  etag: '"e-3"',
  idempotencyKey: "key-1",
};

function harness(answer: (path: string, init?: RequestInit) => Response) {
  const calls: { path: string; init?: RequestInit }[] = [];
  const fetcher = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
    const url = new URL(String(input));
    if (url.pathname === "/api/v1/session") return Response.json({ csrfToken: "csrf" });
    calls.push({ path: url.pathname + url.search, init });
    return answer(url.pathname + url.search, init);
  });
  const client = createApiClient({
    origin: "http://localhost",
    fetch: fetcher,
    eventSource: () => {
      throw new Error("unused");
    },
    online: () => true,
  });
  return { client, calls };
}

describe("knowledge API client", () => {
  it("reads both scopes and keeps the ETag of a detail", async () => {
    const h = harness(() => Response.json({ items: [] }, { headers: { ETag: '"e-3"' } }));
    await h.client.knowledgeSources("p 1", { waiting: true, status: "", limit: 200 });
    await h.client.knowledgeSources(null);
    expect(await h.client.knowledgeSource(null, "s1")).toMatchObject({ etag: '"e-3"' });
    expect(await h.client.knowledgeVersion("p 1", "v1")).toMatchObject({ etag: '"e-3"' });
    await h.client.knowledgeProposals("p 1", "c");
    expect(h.calls.map((call) => call.path)).toEqual([
      "/api/v1/projects/p%201/knowledge/sources?waiting=true&limit=200",
      "/api/v1/knowledge/sources",
      "/api/v1/knowledge/sources/s1",
      "/api/v1/projects/p%201/knowledge/versions/v1",
      "/api/v1/projects/p%201/knowledge/proposals?cursor=c",
    ]);
  });

  it("throws missing for an unknown or foreign object", async () => {
    const h = harness(() => Response.json({ code: "not_found" }, { status: 404 }));
    await expect(h.client.knowledgeSource("p", "s")).rejects.toThrow("missing");
  });

  const actions: [KnowledgeAction, string, Record<string, unknown>][] = [
    [
      { ...seen, action: "draft", title: "t", tags: ["x"], body: "b" },
      "sources/v1/drafts",
      { title: "t", tags: ["x"], body: "b" },
    ],
    [{ ...seen, action: "submit" }, "versions/v1/submit", {}],
    [{ ...seen, action: "approve" }, "versions/v1/approve", {}],
    [{ ...seen, action: "share" }, "versions/v1/share", {}],
    [
      { ...seen, action: "publish", sourceRevision: 2, acceptUnmeasured: true },
      "versions/v1/publish",
      { sourceRevision: 2, acceptUnmeasured: true },
    ],
    [{ ...seen, action: "revoke_version", reason: "rights" }, "versions/v1/revoke", { reason: "rights" }],
    [{ ...seen, action: "revoke_source", reason: "outdated" }, "sources/v1/revoke", { reason: "outdated" }],
  ];

  it.each(actions)("sends %# with the seen state", async (input, path, extra) => {
    const h = harness(() => Response.json({ kind: "recorded", value: { versionId: "v2" } }));
    expect(await h.client.knowledgeCommand(input)).toEqual({ kind: "recorded", value: { versionId: "v2" } });
    expect(h.calls[0].path).toBe(`/api/v1/projects/p%201/knowledge/${path}`);
    expect(JSON.parse(String(h.calls[0].init?.body))).toEqual({
      revision: 3,
      digest: seen.digest,
      ...extra,
    });
    expect(h.calls[0].init?.headers).toMatchObject({
      "Idempotency-Key": "key-1",
      "If-Match": '"e-3"',
      "X-CSRF-Token": "csrf",
    });
  });

  it.each([
    [412, { kind: "stale", current_revision: 4 }, { kind: "stale" }],
    [428, { kind: "precondition_required" }, { kind: "stale" }],
    [412, { code: "stale_digest" }, { kind: "stale" }],
    [409, { code: "not_pending" }, { kind: "refused", code: "not_pending" }],
    [422, { code: "not_measured" }, { kind: "refused", code: "not_measured" }],
    [403, { code: "owner_required" }, { kind: "refused", code: "owner_required" }],
    [
      409,
      { kind: "conflict", code: "idempotency_conflict" },
      { kind: "refused", code: "idempotency_conflict" },
    ],
    [202, { kind: "pending", status_url: "/x" }, { kind: "pending" }],
  ])("reads the recorded answer %i %o", async (status, body, result) => {
    const h = harness(() => Response.json(body, { status }));
    expect(await h.client.knowledgeCommand({ ...seen, action: "approve" })).toEqual(result);
  });

  it("treats a lost answer as unknown", async () => {
    const h = harness(() => new Response("bad gateway", { status: 502 }));
    await expect(h.client.knowledgeCommand({ ...seen, action: "approve" })).rejects.toThrow("response_lost");
  });
});
