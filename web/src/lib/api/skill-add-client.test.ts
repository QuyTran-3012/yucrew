import { expect, it } from "vitest";
import { skillAddApi } from "./skill-add-client";
import { skillAddFixture } from "../fixture/skill-add";

it("sends the contract paths, bodies and fencing headers", async () => {
  const calls: { path: string; init?: RequestInit }[] = [];
  const api = skillAddApi({
    request: async (path, init) => {
      calls.push({ path, init });
      return Response.json({ searchId: "s" });
    },
    token: async () => "csrf",
  });
  await api.createSkillSearch({ kind: "need", text: "Vue" }, "intent");
  await api.readSkillSearch("a/b", "candidate", '"2"', "read");
  await api.communitySkillSearch("a/b", '"2"', "community");
  expect(calls[2].path).toBe("/api/v1/skills/searches/a%2Fb/community");
  expect(new Headers(calls[2].init?.headers).get("Idempotency-Key")).toBe("community");
  expect(new Headers(calls[2].init?.headers).get("If-Match")).toBe('"2"');
  expect(calls[0].path).toBe("/api/v1/skills/searches");
  expect(JSON.parse(String(calls[0].init?.body))).toEqual({ kind: "need", text: "Vue" });
  expect(new Headers(calls[0].init?.headers).get("Idempotency-Key")).toBe("intent");
  expect(calls[1].path).toBe("/api/v1/skills/searches/a%2Fb/read");
  expect(new Headers(calls[1].init?.headers).get("If-Match")).toBe('"2"');
});

it("provides scenarios and restores searches from fixture storage", async () => {
  const data = new Map<string, string>();
  const storage = {
    getItem: (k: string) => data.get(k) ?? null,
    setItem: (k: string, v: string) => {
      data.set(k, v);
    },
  };
  const client = skillAddFixture(storage, true);
  for (const name of ["plugin", "mcp", "dangerous"]) {
    const { searchId } = await client.createSkillSearch(
      { kind: "link", url: `https://github.com/example/${name}` },
      name,
    );
    const search = await client.skillSearch(searchId);
    await client.readSkillSearch(searchId, search.candidates[0].id, search.etag, `read-${name}`);
    const ticket = (await client.skillSearch(searchId)).ticket!;
    if (name === "plugin") expect(ticket.parts).toContainEqual({ kind: "hook", name: "hook", used: false });
    if (name === "mcp") expect(ticket.kind).toBe("mcp");
    if (name === "dangerous") expect(ticket.dangerous).toBe(true);
  }
  const restored = await skillAddFixture(storage, true).skillSearches();
  expect(restored.kind === "done" && restored.items).toHaveLength(3);
  expect(await skillAddFixture(storage, false).skillSearches()).toEqual({ kind: "not_allowed" });
});

it("hides the block on a missing endpoint", async () => {
  const api = skillAddApi({
    request: async () => new Response(null, { status: 404 }),
    token: async () => "csrf",
  });
  expect(await api.skillSearches()).toEqual({ kind: "not_supported" });
});
