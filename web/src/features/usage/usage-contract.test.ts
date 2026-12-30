import { describe, expect, it } from "vitest";
import { createApiClient } from "@/lib/api/api-client";
import { createFixtureClient } from "@/lib/fixture/fixture-client";
import { load, save } from "@/lib/fixture/storage";
import type { StudioClient } from "@/lib/studio-client";

it("sends the exact usage call and all-project summary URLs", async () => {
  const urls: string[] = [];
  const client = createApiClient({
    origin: "http://localhost",
    fetch: async (input) => {
      const url = new URL(String(input));
      urls.push(`${url.pathname}?${url.searchParams.toString()}`);
      return Response.json({ items: [], nextCursor: null, timezone: "UTC", total: {} });
    },
    eventSource: () => {
      throw new Error("unused");
    },
    online: () => true,
  });
  await client.usageCalls("project one", {
    by: "stage",
    key: "",
    from: "2026-12-01",
    to: "2026-12-25",
    cursor: "page/2",
  });
  await client.allUsageSummary({ by: "project", from: "2026-12-01", to: "2026-12-25" });
  expect(urls).toEqual([
    "/api/v1/projects/project%20one/usage/calls?by=stage&key=&from=2026-12-01&to=2026-12-25&cursor=page%2F2&limit=50",
    "/api/v1/usage/summary?by=project&from=2026-12-01&to=2026-12-25",
  ]);
});

it("identifies a forbidden all-project summary response", async () => {
  const client = createApiClient({
    origin: "http://localhost",
    fetch: async () => new Response(null, { status: 404 }),
    eventSource: () => {
      throw new Error("unused");
    },
    online: () => true,
  });
  await expect(client.allUsageSummary({ by: "project" })).rejects.toMatchObject({
    code: "all_projects_unavailable",
  });
});

function harness(api: boolean) {
  let raw: string | null = null;
  const storage = {
    getItem: () => raw,
    setItem: (_key: string, value: string) => {
      raw = value;
    },
  };
  const data = load(storage).data;
  const attempt = data.projects[0].attempts[0];
  attempt.reservedTokens = 100;
  attempt.pendingTokens = 100;
  save(storage, data);
  const fixture = createFixtureClient({
    storage,
    locks: { request: async (_name, callback) => callback() },
    clock: () => "2026-12-23T08:00:00Z",
    id: () => "id",
    online: () => true,
    onStorage: () => () => {},
  });
  const projectId = data.projects[0].projectId;
  const run = data.projects[0].stageRuns.find((r) => r.data.stage_run_id === attempt.data.stage_run_id)!;
  const request = data.projects[0].requests.find((r) => r.data.request_id === run.data.request_id)!;
  const fetcher: typeof fetch = async (input, init) => {
    const url = new URL(String(input));
    if (url.pathname === "/api/v1/session") return Response.json({ csrfToken: "csrf" });
    if (url.pathname === `/api/v1/projects/${projectId}/usage/summary`) {
      const by = url.searchParams.get("by") as import("@/lib/studio-client").UsageGroup;
      return Response.json(await fixture.usageSummary(projectId, { by }));
    }
    if (url.pathname === "/api/v1/usage/summary") {
      const by = url.searchParams.get("by") as import("@/lib/studio-client").UsageGroup;
      return Response.json(await fixture.allUsageSummary({ by }));
    }
    if (url.pathname.endsWith("/usage/calls")) return Response.json({ items: [], nextCursor: null });
    const headers = init?.headers as Record<string, string>;
    if (url.pathname.endsWith("/budget") && init?.method === "POST") {
      const body = JSON.parse(String(init.body));
      return Response.json(
        await fixture.raiseBudget({
          ...body,
          projectId,
          requestId: request.data.request_id,
          etag: headers["If-Match"],
          idempotencyKey: headers["Idempotency-Key"],
        }),
      );
    }
    if (url.pathname.endsWith("/budget-policy") && init?.method === "POST") {
      const body = JSON.parse(String(init.body));
      const answer = await fixture.changeDailyLimit({
        ...body,
        projectId,
        etag: headers["If-Match"],
        idempotencyKey: headers["Idempotency-Key"],
      });
      const status =
        answer.kind === "stale"
          ? 412
          : answer.kind === "conflict"
            ? 409
            : answer.kind === "blocked"
              ? 422
              : 200;
      return Response.json(answer, { status });
    }
    if (url.pathname.endsWith("/budget-policy")) {
      const answer = await fixture.dailyLimit(projectId, url.searchParams.get("cursor") ?? undefined);
      return Response.json(answer, { headers: { ETag: answer.etag } });
    }
    if (url.pathname.endsWith("/budget"))
      return Response.json(await fixture.budget(projectId, request.data.request_id));
    if (url.pathname.endsWith("/resolve")) {
      const body = JSON.parse(String(init?.body));
      return Response.json(
        await fixture.resolveReservation({
          ...body,
          projectId,
          reservationId: attempt.data.attempt_id,
          idempotencyKey: headers["Idempotency-Key"],
        }),
      );
    }
    return Response.json(await fixture.reservations(projectId, "pending"));
  };
  const client: StudioClient = api
    ? createApiClient({
        origin: "http://localhost",
        fetch: fetcher,
        eventSource: () => {
          throw new Error("unused");
        },
        online: () => true,
      })
    : fixture;
  return { client, fixture, projectId, request, attempt };
}

describe.each([false, true])("usage contract via API=%s", (api) => {
  it("reads and changes daily limits with matching stale, conflict, and validation answers", async () => {
    const { client, projectId } = harness(api);
    const before = await client.dailyLimit(projectId);
    const input = {
      projectId,
      etag: before.etag,
      revision: before.revision,
      dayTokens: before.dayTokens + 1000,
      alertPercent: 90,
      reason: "Increase capacity",
      idempotencyKey: "daily-limit",
    };
    expect((await client.changeDailyLimit(input)).kind).toBe("recorded");
    expect((await client.changeDailyLimit({ ...input, dayTokens: input.dayTokens + 1 })).kind).toBe(
      "conflict",
    );
    expect((await client.changeDailyLimit({ ...input, idempotencyKey: "stale", etag: "old" })).kind).toBe(
      "stale",
    );
    expect((await client.changeDailyLimit({ ...input, idempotencyKey: "invalid", reason: " " })).kind).toBe(
      "blocked",
    );
  });
  it("supports the added groups, project summary and call paging contract", async () => {
    const { client, projectId } = harness(api);
    for (const by of ["cli", "provider"] as const) {
      const summary = await client.usageSummary(projectId, { by });
      expect(summary.timezone).toBe("Asia/Ho_Chi_Minh");
    }
    const page = await client.usageCalls(projectId, { by: "provider", key: "" });
    expect(Array.isArray(page.items)).toBe(true);
    expect(page.items.every((item) => item.projectId === projectId)).toBe(true);
    const all = await client.allUsageSummary({ by: "project" });
    expect(all.items.every((item) => item.key !== null)).toBe(true);
    expect(all.items.reduce((sum, item) => sum + item.calls, 0)).toBe(all.total.calls);
  });
  it("raises a limit and settles a pending reservation once", async () => {
    const { client, fixture, projectId, request, attempt } = harness(api);
    const before = (await client.budget(projectId, request.data.request_id)).funds.find(
      (f) => f.scope === "request",
    )!;
    const raise = {
      projectId,
      requestId: request.data.request_id,
      revision: request.revision,
      etag: request.etag,
      idempotencyKey: "raise",
      limitTokens: (before.limit ?? 0) + 1000,
    };
    expect((await client.raiseBudget(raise)).kind).toBe("recorded");
    expect(
      (await client.budget(projectId, request.data.request_id)).funds.find((f) => f.scope === "request")!
        .limit,
    ).toBe(raise.limitTokens);
    const fresh = (await fixture.snapshot(projectId)).requests.find(
      (r) => r.data.request_id === request.data.request_id,
    )!;
    expect(
      (
        await client.raiseBudget({
          ...raise,
          revision: fresh.revision,
          etag: fresh.etag,
          idempotencyKey: "lower",
          limitTokens: raise.limitTokens - 1,
        })
      ).kind,
    ).toBe("blocked");
    expect(
      (await client.reservations(projectId, "pending")).items.some((v) => v.id === attempt.data.attempt_id),
    ).toBe(true);
    const resolve = {
      projectId,
      reservationId: attempt.data.attempt_id,
      actualTokens: 60,
      idempotencyKey: "resolve",
    };
    expect((await client.resolveReservation(resolve)).kind).toBe("recorded");
    expect((await client.resolveReservation(resolve)).kind).toBe("recorded");
    const after = (await client.budget(projectId, request.data.request_id)).funds.find(
      (f) => f.scope === "request",
    )!;
    expect(after.spent).toBe(before.spent + 60);
    expect(after.held).toBe(before.held - 100);
    expect(
      (await client.reservations(projectId, "pending")).items.some((v) => v.id === attempt.data.attempt_id),
    ).toBe(false);
  });
});

it("sends global daily policy changes to the owner path with If-Match and reads 412", async () => {
  const calls: Array<{ url: string; init?: RequestInit }> = [];
  const client = createApiClient({
    origin: "http://localhost",
    online: () => true,
    eventSource: () => {
      throw new Error("unused");
    },
    fetch: async (input, init) => {
      const url = String(input);
      calls.push({ url, init });
      if (url.endsWith("/api/v1/session")) return Response.json({ csrfToken: "csrf" });
      return Response.json({ kind: "stale", current_revision: 8 }, { status: 412 });
    },
  });
  const answer = await client.changeDailyLimit({
    projectId: null,
    etag: '"global-7"',
    revision: 7,
    dayTokens: 400,
    alertPercent: 90,
    reason: "Adjust",
    idempotencyKey: "global-change",
  });
  const post = calls.find(({ init }) => init?.method === "POST");
  expect(post?.url).toBe("http://localhost/api/v1/budget-policy");
  expect(new Headers(post?.init?.headers).get("If-Match")).toBe('"global-7"');
  expect(answer).toEqual({ kind: "stale", currentRevision: 8 });
});

import { vi } from "vitest";

import { createHarness } from "@/lib/fixture/test-harness";
import type { UsageSummary } from "@/lib/studio-client";

const empty: UsageSummary = {
  items: [],
  merged: { requests: 0, tokens: null, perRequest: null, missingCalls: 0 },
  timezone: "Asia/Ho_Chi_Minh",
  total: {
    key: null,
    label: null,
    calls: 0,
    missingCalls: 0,
    spent: 0,
    input: 0,
    cacheRead: 0,
    cacheWrite: 0,
    output: 0,
    failedTokens: 0,
    repairTokens: 0,
    cost: {},
    unpricedCalls: 0,
  },
};
const api = createApiClient({
  origin: "http://localhost",
  fetch: vi.fn(async () => Response.json(empty)),
  online: () => true,
  eventSource: () => {
    throw new Error("unused");
  },
});
const fixture = createHarness();
describe.each([
  ["API", api, "project"],
  ["fixture", fixture.client, fixture.projectId],
] as const)("usage contract: %s", (_name, client, project) => {
  it("returns matching keys and zero totals for an empty range", async () => {
    const result = await client.usageSummary(project, { by: "day", from: "9999-01-01" });
    expect(Object.keys(result.total).sort()).toEqual(Object.keys(empty.total).sort());
    expect(result).toEqual(empty);
  });
});
