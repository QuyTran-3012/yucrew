import { expect, it, vi } from "vitest";
import { createApiClient } from "./api-client";
import { createHarness } from "../fixture/test-harness";
import { registry } from "../registry";

it("shares the skills contract between fixture and API and scopes projects", async () => {
  const fixture = createHarness().client;
  const result = await fixture.skills("fixture-workspace");
  expect(result.kind).toBe("done");
  if (result.kind !== "done") throw Error();
  expect(result.value.stages).toHaveLength(Object.keys(registry.stages).length);
  expect(result.value.skills.some((skill) => skill.source === "repository")).toBe(true);
  for (const key of ["packages", "files", "request", "signals"] as const)
    expect(
      result.value.skills.some((skill) => skill.uses.some((use) => use.conditions[key].length > 0)),
    ).toBe(true);
  expect(result.value.project?.stages.flatMap((s) => s.skills.map((x) => x.reason))).toEqual(
    expect.arrayContaining(["unavailable", "deps_any", "signals_any", "unused"]),
  );
  expect(await fixture.skills("other")).toEqual({ kind: "not_found" });
  const calls: string[] = [];
  const fetcher = vi.fn<typeof fetch>().mockImplementation(async (input) => {
    calls.push(new URL(String(input)).pathname + new URL(String(input)).search);
    return Response.json(result.value);
  });
  const api = createApiClient({
    origin: "http://localhost",
    fetch: fetcher,
    online: () => true,
    eventSource: () => {
      throw Error();
    },
  });
  expect(await api.skills("fixture workspace")).toEqual(result);
  expect(calls).toContain("/api/v1/skills?projectId=fixture+workspace");
});

it("maps forbidden and missing responses and omits an absent project", async () => {
  let status = 403;
  const calls: string[] = [];
  const fetcher = vi.fn<typeof fetch>().mockImplementation(async (input) => {
    calls.push(new URL(String(input)).pathname + new URL(String(input)).search);
    return Response.json({}, { status });
  });
  const client = createApiClient({
    origin: "http://localhost",
    fetch: fetcher,
    online: () => true,
    eventSource: () => {
      throw Error();
    },
  });
  expect(await client.skills(null)).toEqual({ kind: "not_allowed" });
  expect(calls).toContain("/api/v1/skills");
  status = 404;
  expect(await client.skills("other")).toEqual({ kind: "not_found" });
});
