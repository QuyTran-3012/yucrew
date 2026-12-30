import { expect, it } from "vitest";
import { agentManagementApi } from "./api/agent-management-client";
import { agentManagementFixture } from "./fixture/agent-management";
import { seed, FIXTURE_NOW } from "./fixture/dataset";
import { registry } from "./registry";

it("reads the three API paths, registry ETag, and maps error codes", async () => {
  const paths: string[] = [];
  const api = agentManagementApi({
    request: async (path) => {
      paths.push(path);
      return new Response(JSON.stringify({ marker: path }), { headers: { ETag: '"v1"' } });
    },
    json: (response) => response.json(),
  });
  expect(await api.fleet()).toEqual({ marker: "/api/v1/fleet" });
  expect(await api.systemHealth()).toEqual({ marker: "/api/v1/system-health" });
  expect(await api.agentRegistry()).toEqual({ value: { marker: "/api/v1/agent-registry" }, etag: '"v1"' });
  await api.fleet("a/b");
  expect(paths[3]).toBe("/api/v1/fleet?projectId=a%2Fb");
  const error = agentManagementApi({
    request: async () => new Response('{"code":"snapshot_corrupt"}', { status: 500 }),
    json: (r) => r.json(),
  });
  await expect(error.fleet()).rejects.toThrow("snapshot_corrupt");
  const missing = agentManagementApi({
    request: async () => new Response("{}", { status: 404 }),
    json: (r) => r.json(),
  });
  await expect(missing.fleet()).rejects.toThrow("missing");
});

it("derives fleet state from attempts while excluding simulated results", async () => {
  const snapshot = structuredClone(seed);
  const attempt = snapshot.attempts[0];
  attempt.endedAt = null;
  const client = agentManagementFixture(
    () => [snapshot],
    () => FIXTURE_NOW,
  );
  const before = await client.fleet();
  expect(before.rows.find((r) => r.role === "manager")?.current.rate).toBeNull();
  expect(before.rows.some((r) => r.state === "running")).toBe(true);
  attempt.endedAt = FIXTURE_NOW;
  const after = await client.fleet();
  expect(after.rows.filter((r) => r.state === "running").length).toBeLessThan(
    before.rows.filter((r) => r.state === "running").length,
  );
  expect(after.rows.every((r) => r.current.rate === null)).toBe(true);
});

it("returns every registry stage and eleven distinct health groups", async () => {
  const client = agentManagementFixture(
    () => [seed],
    () => FIXTURE_NOW,
  );
  const { value } = await client.agentRegistry();
  expect(value.active).toBe(false);
  expect(value.pointerRevision).toBe(0);
  expect(value.stages.map((s) => s.id).sort()).toEqual(Object.keys(registry.stages).sort());
  for (const stage of value.stages) expect(stage.settings !== null).toBe(stage.kind === "llm");
  const health = await client.systemHealth();
  expect(new Set(health.groups.map((g) => g.id)).size).toBe(11);
  expect(health.groups.map((g) => g.state)).toEqual(expect.arrayContaining(["attention", "no_data", "down"]));
});

it("exposes live fixture views through StudioClient and reflects open gates", async () => {
  const { createHarness } = await import("./fixture/test-harness");
  const { client, projectId } = createHarness();
  const snapshot = await client.snapshot(projectId);
  const health = await client.systemHealth();
  const { pendingGates } = await import("./studio-client");
  const gates = pendingGates(snapshot);
  expect(health.decisions.map((d) => d.code)).toEqual(
    snapshot.managerDecisions
      .filter((d) => d.cause !== "route")
      .sort((a, b) => b.at.localeCompare(a.at))
      .slice(0, 5)
      .map((d) => d.code),
  );
  expect(health.groups.find((g) => g.id === "approvals")?.params).toEqual(
    gates.length ? { count: gates.length, oldestAt: gates.map((g) => g.openedAt).sort()[0] } : {},
  );
  expect((await client.fleet()).asOf).toBe("2026-12-23T08:00:00Z");
  expect((await client.agentRegistry()).value.stages).toHaveLength(Object.keys(registry.stages).length);
});
