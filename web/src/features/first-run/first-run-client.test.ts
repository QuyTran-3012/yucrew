import { expect, it, vi } from "vitest";
import { createApiClient } from "@/lib/api/api-client";

const state = {
  mode: "real",
  recoveryConfirmed: true,
  recoveryReminder: false,
  skippedSteps: [],
  closed: false,
  dailyTokenLimit: 2000000,
  revision: 3,
  etag: '"first-run-3"',
  steps: [],
};
const makeClient = (fetcher: typeof fetch, online = true) =>
  createApiClient({
    origin: "http://localhost",
    fetch: fetcher,
    online: () => online,
    eventSource: () => {
      throw Error("unused");
    },
  });

it("reads the first-run state and writes revision, etag, and one idempotency key", async () => {
  const calls: RequestInit[] = [];
  const fetcher = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
    if (new URL(String(input)).pathname.endsWith("/session")) return Response.json({ csrfToken: "csrf" });
    if (init?.method) calls.push(init);
    return Response.json(state);
  });
  const client = makeClient(fetcher);
  expect(await client.firstRun()).toEqual(state);
  expect(
    await client.changeFirstRun({ revision: 3, etag: state.etag, idempotencyKey: "same-key", mode: "real" }),
  ).toEqual(state);
  expect(calls[0].headers).toEqual(
    expect.objectContaining({
      "If-Match": state.etag,
      "Idempotency-Key": "same-key",
      "X-CSRF-Token": "csrf",
    }),
  );
  expect(JSON.parse(String(calls[0].body))).toEqual({ revision: 3, mode: "real" });
});

it.each([
  ["invalid_request", 422],
  ["invalid_idempotency_key", 422],
  ["idempotency_conflict", 409],
  ["stale_revision", 412],
  ["precondition_required", 428],
  ["not_found", 404],
])("preserves API error code %s", async (code, status) => {
  const fetcher = vi.fn<typeof fetch>().mockImplementation(async (input) => {
    if (new URL(String(input)).pathname.endsWith("/session")) return Response.json({ csrfToken: "csrf" });
    return Response.json({ code }, { status });
  });
  await expect(
    makeClient(fetcher).changeFirstRun({ revision: 0, etag: '"e"', idempotencyKey: "key", closed: true }),
  ).rejects.toThrow(code);
});

it("blocks an offline write before asking for a CSRF token", async () => {
  const fetcher = vi.fn<typeof fetch>();
  await expect(
    makeClient(fetcher, false).changeFirstRun({
      revision: 0,
      etag: '"e"',
      idempotencyKey: "key",
      closed: true,
    }),
  ).rejects.toThrow("offline");
  expect(fetcher).not.toHaveBeenCalled();
});
