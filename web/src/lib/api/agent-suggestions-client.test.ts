import { describe, expect, it, vi } from "vitest";
import { agentSuggestionsApi } from "./agent-suggestions-client";

describe("suggestions API", () => {
  it("sends the stage, cursor and guarded command", async () => {
    const request = vi
      .fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ items: [], nextCursor: null })))
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ kind: "recorded", value: { id: "draft", revision: 1 } })),
      );
    const client = agentSuggestionsApi({ request, json: (r) => r.json(), token: async () => "csrf" });
    await client.agentSuggestions({ stage: "implement", cursor: "next" });
    expect(request.mock.calls[0][0]).toContain("stage=implement&cursor=next");
    expect(await client.draftSuggestion({ id: "a/b", revision: 1, etag: '"v1"', key: "key" })).toEqual({
      kind: "recorded",
      value: { id: "draft", revision: 1 },
    });
    expect(request.mock.calls[1][0]).toContain("a%2Fb/draft");
    expect(request.mock.calls[1][1]).toMatchObject({
      method: "POST",
      headers: { "If-Match": '"v1"', "Idempotency-Key": "key", "X-CSRF-Token": "csrf" },
      body: '{"revision":1}',
    });
  });
});

it("preserves command outcomes and sends dismiss", async () => {
  let response = Response.json({});
  const request = vi.fn(async (path: string) => {
    void path;
    return response.clone();
  });
  const client = agentSuggestionsApi({ request, json: (r) => r.json(), token: async () => "csrf" });
  const input = { id: "x", revision: 2, etag: '"2"', key: "k" };
  for (const [body, status, expected] of [
    [{ kind: "stale", current_revision: 3 }, 200, { kind: "stale", currentRevision: 3 }],
    [{ kind: "conflict", code: "draft_exists" }, 200, { kind: "conflict", code: "draft_exists" }],
    [{ code: "invalid_request" }, 422, { kind: "refused", code: "invalid_request" }],
    [{}, 404, { kind: "not_found" }],
    [{}, 200, { kind: "result_unknown" }],
  ] as const) {
    response = Response.json(body, { status });
    expect(await client.dismissSuggestion(input)).toEqual(expected);
  }
  expect(request.mock.calls[0][0]).toContain("/x/dismiss");
});
