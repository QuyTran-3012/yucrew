import { expect, it } from "vitest";
import { pendingGates } from "../studio-client";
import { seed } from "./dataset";
import { reduce } from "./reducer";
import { approve, requestChanges } from "./test-helpers";
it("imports receipt calls once when a PR repair starts another implementation", () => {
  let s = reduce(seed, approve("AP-PLAN-1")).next;
  const id = s.requests.find((r) => r.data.key === "REQ-071")!.data.request_id;
  for (let n = 0; n < 40; n++) {
    const gate = pendingGates(s).find((g) => g.requestId === id);
    if (gate?.gate === "pr") {
      s = reduce(s, requestChanges(gate.gateRunId, { idempotencyKey: "repair" }, s)).next;
      break;
    }
    const r = s.requests.find((r) => r.data.request_id === id)!;
    s = reduce(s, {
      operation: "advance",
      input: {
        projectId: s.projectId,
        requestId: id,
        revision: r.revision,
        etag: r.etag,
        idempotencyKey: `usage-${n}`,
      },
      at: "2026-12-23T10:00:00Z",
      id: `usage-${n}`,
      actor: "owner",
    }).next;
  }
  const usage = s.attempts.flatMap((a) => a.usage ?? []);
  const calls = usage.map((u) => JSON.stringify([u.provider, u.source_namespace, u.provider_call_id]));
  expect(calls.length).toBe(new Set(calls).size);
});

import { createHarness } from "./test-harness";

it("summarizes the same calls for every grouping and exposes a daily fund", async () => {
  const { client, projectId } = createHarness();
  const summaries = await Promise.all(
    (["stage", "task", "request", "model", "day"] as const).map((by) =>
      client.usageSummary(projectId, { by }),
    ),
  );
  for (const summary of summaries) {
    expect(summary.total.calls).toBe(summaries[0].total.calls);
    expect(summary.total.spent).toBe(summaries[0].total.spent);
    expect(summary.items.reduce((n, row) => n + row.calls, 0)).toBe(summary.total.calls);
  }
  expect((await client.budget(projectId)).funds.some((fund) => fund.scope === "project_day")).toBe(true);
});

it("adds one Ask Manager call only to the all-project fixture", async () => {
  const { fixtureAllSummary, fixtureSummary } = await import("./usage");
  const { client, projectId } = createHarness({ allProjects: true });
  const allProjects = await client.listProjects();
  const sources = await Promise.all(
    allProjects.map(async (project) => ({
      projectId: project.projectId,
      projectName: project.name,
      snapshot: await client.snapshot(project.projectId),
    })),
  );
  for (const by of ["project", "model", "day", "cli", "provider"] as const) {
    const summary = fixtureAllSummary(sources, { by });
    const baseline = sources.reduce(
      (sum, source) =>
        sum + fixtureSummary(source.snapshot, { by: by === "project" ? "stage" : by }).total.calls,
      0,
    );
    expect(summary.items.reduce((sum, row) => sum + row.calls, 0)).toBe(summary.total.calls);
    expect(summary.total.calls).toBe(baseline + 1);
    const askKey = {
      project: "ask-manager",
      model: "gpt-6.1-luna",
      day: "2026-12-23",
      cli: "ask-manager",
      provider: "openai",
    }[by];
    if (askKey === "ask-manager") expect(summary.items.find((row) => row.key === askKey)?.calls).toBe(1);
    expect(summary.items.map((row) => row.key)).toContain(askKey);
    for (const field of ["spent", "input", "output"] as const)
      expect(summary.items.reduce((sum, row) => sum + (row[field] ?? 0), 0)).toBe(summary.total[field]);
    const before = fixtureAllSummary(sources, { by, to: "2026-12-22" });
    expect(before.items.map((row) => row.key)).not.toContain("ask-manager");
    expect(before.items.reduce((sum, row) => sum + row.calls, 0)).toBe(before.total.calls);
  }
  expect((await client.usageSummary(projectId, { by: "stage" })).items).not.toContainEqual(
    expect.objectContaining({ key: "ask-manager" }),
  );
});

it("denies summaries and budgets for another project", async () => {
  const { client, foreignProjectId } = createHarness();
  await expect(client.usageSummary(foreignProjectId, { by: "stage" })).rejects.toThrow();
  await expect(client.budget(foreignProjectId)).rejects.toThrow();
});

it("distinguishes an empty set from calls with unknown usage", async () => {
  const { fixtureSummary } = await import("./usage");
  const empty = fixtureSummary({ ...seed, attempts: [] }, { by: "stage" }).total;
  expect([
    empty.spent,
    empty.input,
    empty.cacheRead,
    empty.cacheWrite,
    empty.output,
    empty.failedTokens,
    empty.repairTokens,
  ]).toEqual([0, 0, 0, 0, 0, 0, 0]);
  const attempt = seed.attempts[0];
  const snapshot = {
    ...seed,
    attempts: [{ ...attempt, usage: [], endedAt: "2026-12-23T10:00:00Z", reservedTokens: 10 }],
  };
  const unknown = fixtureSummary(snapshot, { by: "stage" }).total;
  expect(unknown.calls).toBe(1);
  expect(unknown.spent).toBeNull();
  expect([unknown.failedTokens, unknown.repairTokens]).toEqual([0, 0]);
});

it("uses local calendar days and counts a later stage run as repair", async () => {
  const { fixtureSummary } = await import("./usage");
  const attempt = seed.attempts.find((a) => (a.usage?.length ?? 0) > 0)!;
  const run = seed.stageRuns.find((r) => r.data.stage_run_id === attempt.data.stage_run_id)!;
  const earlier = structuredClone(run);
  earlier.data.stage_run_id = "earlier-run";
  const call = { ...attempt.usage![0], observed_at: "2026-01-01T17:00:00Z", input_total: 3, output_total: 2 };
  const snapshot = { ...seed, stageRuns: [earlier, run], attempts: [{ ...attempt, usage: [call] }] };
  const result = fixtureSummary(snapshot, { by: "day", from: "2026-01-02", to: "2026-01-02" });
  expect(result.items[0].key).toBe("2026-01-02");
  expect(result.total.repairTokens).toBe(5);
});

it("preserves a known zero when another failed call is unknown", async () => {
  const { fixtureSummary } = await import("./usage");
  const attempt = seed.attempts.find((a) => (a.usage?.length ?? 0) > 0)!;
  const call = attempt.usage![0];
  const snapshot = {
    ...seed,
    attempts: [
      {
        ...attempt,
        data: { ...attempt.data, error_kind: "timeout" as const },
        usage: [
          { ...call, input_total: 0, output_total: 0 },
          { ...call, input_total: null, output_total: null },
        ],
      },
    ],
  };
  expect(fixtureSummary(snapshot, { by: "stage" }).total.failedTokens).toBe(0);
});

it("raises the request limit but never lowers it", async () => {
  const { client, projectId } = createHarness();
  const request = (await client.snapshot(projectId)).requests[0];
  const initial = (await client.budget(projectId, request.data.request_id)).funds.find(
    (f) => f.scope === "request",
  )!;
  const input = {
    projectId,
    requestId: request.data.request_id,
    revision: request.revision,
    etag: request.etag,
    idempotencyKey: "raise-test",
    limitTokens: (initial.limit ?? 0) + 1000,
  };
  expect((await client.raiseBudget(input)).kind).toBe("recorded");
  const updated = (await client.budget(projectId, request.data.request_id)).funds.find(
    (f) => f.scope === "request",
  )!;
  expect(updated.limit).toBe(input.limitTokens);
  const fresh = (await client.snapshot(projectId)).requests.find(
    (r) => r.data.request_id === request.data.request_id,
  )!;
  expect(
    (
      await client.raiseBudget({
        ...input,
        revision: fresh.revision,
        etag: fresh.etag,
        idempotencyKey: "lower-test",
        limitTokens: input.limitTokens - 1,
      })
    ).kind,
  ).toBe("blocked");
});

it("lists pending attempts and settles their held amount exactly once", async () => {
  const { load, save } = await import("./storage");
  const { createFixtureClient } = await import("./fixture-client");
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
  const client = createFixtureClient({
    storage,
    locks: { request: async (_name, callback) => callback() },
    clock: () => "2026-12-23T08:00:00Z",
    id: () => "settle",
    online: () => true,
    onStorage: () => () => {},
  });
  const projectId = data.projects[0].projectId;
  const page = await client.reservations(projectId, "pending");
  expect(page.items.some((v) => v.id === attempt.data.attempt_id && v.held === 100)).toBe(true);
  const requestId = data.projects[0].stageRuns.find((r) => r.data.stage_run_id === attempt.data.stage_run_id)!
    .data.request_id;
  const before = (await client.budget(projectId, requestId)).funds.find((f) => f.scope === "request")!;
  const input = {
    projectId,
    reservationId: attempt.data.attempt_id,
    actualTokens: 60,
    idempotencyKey: "settle",
  };
  expect((await client.resolveReservation(input)).kind).toBe("recorded");
  expect((await client.resolveReservation(input)).kind).toBe("recorded");
  const after = (await client.budget(projectId, requestId)).funds.find((f) => f.scope === "request")!;
  expect(after.spent).toBe(before.spent + 60);
  expect(after.held).toBe(before.held - 100);
  expect(
    (await client.reservations(projectId, "pending")).items.some((v) => v.id === attempt.data.attempt_id),
  ).toBe(false);
});

it("returns active minutes and the raised time limit for a request", async () => {
  const { fixtureBudget } = await import("./usage");
  const request = seed.requests[0];
  const run = seed.stageRuns.find((r) => r.data.request_id === request.data.request_id)!;
  const attempt = seed.attempts.find((a) => a.data.stage_run_id === run.data.stage_run_id)!;
  const snapshot = {
    ...seed,
    requests: [{ ...request, fixtureLimitMinutes: 1234 }],
    stageRuns: [run],
    attempts: [{ ...attempt, startedAt: "2026-01-01T00:00:00Z", endedAt: "2026-01-01T00:02:05Z" }],
  };
  expect(fixtureBudget(snapshot, request.data.request_id, "2026-01-01T00:03:00Z").time).toEqual({
    limitMinutes: 1234,
    usedMinutes: 2,
  });
  expect(fixtureBudget(snapshot, undefined, "2026-01-01T00:03:00Z").time).toBeNull();
});

it("never reports less held than waiting for reconciliation", async () => {
  const { fixtureBudget } = await import("./usage");
  const ids = seed.requests.map((r) => r.data.request_id);
  const funds = [undefined, ...ids].flatMap((id) => fixtureBudget(seed, id, "2026-12-23T08:00:00Z").funds);
  expect(funds.some((f) => f.pending > 0)).toBe(true);
  for (const f of funds) {
    expect(f.held).toBeGreaterThanOrEqual(f.pending);
    if (f.limit !== null) expect(f.available).toBe(f.limit - f.spent - f.held);
  }
});
