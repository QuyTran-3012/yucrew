import { describe, expect, it } from "vitest";
import { bootstrapLinkFixture } from "./bootstrap-link";
import { createHarness } from "./test-harness";
import scaffoldManifest from "../../../../config/templates/next-web/1.0.1/files/package.json";
import { registry, resolveStages } from "../registry";

function setup(status = "ready", baseMoved = false) {
  const values = new Map<string, string>();
  values.set(
    "aegisflow-bootstrap-links",
    JSON.stringify({
      links: { p1: { intentId: "i1", name: "Demo", status, requestId: null, baseMoved } },
      keys: {},
    }),
  );
  const storage = {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => {
      values.set(key, value);
    },
  };
  return { storage, client: bootstrapLinkFixture(storage, createHarness().client) };
}

describe("bootstrap design fixture", () => {
  it.each([undefined, "skip", "auto", "always"] as const)(
    "matches the server for %s",
    async (designChoice) => {
      const { client, storage } = setup();
      const body = designChoice ? { designChoice } : {};
      const result = await client.bootstrapScaffold("p1", body, "first");
      expect(await client.bootstrapScaffold("p1", body, "first")).toEqual(result);
      const snapshot = await client.snapshot("p1");
      const request = snapshot.requests[0];
      const workflow = !designChoice || designChoice === "skip" ? "scaffold" : "scaffold-design";
      expect(request.workflow).toBe(workflow);
      expect(request.flags.design_choice).toBe(workflow === "scaffold" ? "auto" : designChoice);
      expect(request.steps).toEqual(
        resolveStages(
          workflow,
          request.flags,
          request.plans.at(-1)!.data.tasks.map((t) => t.key),
        ),
      );
      expect(snapshot.stageRuns.map((run) => run.data.stage_id)).toEqual(
        registry.workflows[workflow].planning,
      );
      expect(snapshot.gates[0]).toMatchObject({ state: "pending", gate: "plan" });
      expect(snapshot.diffs).toEqual([]);
      expect(snapshot.artifacts.some((a) => a.content.kind === "system_design")).toBe(
        workflow === "scaffold-design",
      );
      if (workflow === "scaffold") expect(request.flags.design).toBeNull();
      if (workflow === "scaffold-design") {
        expect(request.flags.design).toBe("full");
        expect(request.designReview.state).toBe("reviewed");
        const design = snapshot.artifacts.find((a) => a.content.kind === "system_design")!;
        if (design.content.kind !== "system_design") throw new Error("missing_design");
        for (const item of design.content.value.stack)
          expect(scaffoldManifest.dependencies[item.name as keyof typeof scaffoldManifest.dependencies]).toBe(
            item.version,
          );
        expect(request.plans.at(-1)!.data.design_digest).toBe(
          snapshot.artifacts.find((a) => a.content.kind === "system_design")!.data.sha256,
        );
      }
      expect((await bootstrapLinkFixture(storage, createHarness().client).snapshot("p1")).requests).toEqual(
        snapshot.requests,
      );
      await expect(
        client.bootstrapScaffold(
          "p1",
          { designChoice: designChoice === "always" ? "skip" : "always" },
          "first",
        ),
      ).rejects.toThrow("idempotency_conflict");
      await expect(client.bootstrapScaffold("p1", body, "another")).rejects.toThrow("already_started");
    },
  );

  it.each([
    ["checking", false, "repository_not_ready"],
    ["ready", true, "base_moved"],
  ] as const)("refuses %s / %s", async (status, moved, code) => {
    const { client } = setup(status, moved);
    await expect(client.bootstrapScaffold("p1", { designChoice: "auto" }, "first")).rejects.toThrow(code);
    expect((await client.snapshot("p1")).requests).toEqual([]);
  });

  it("lists the created project for navigation", async () => {
    const { client } = setup();
    expect(await client.listProjects()).toContainEqual({ projectId: "p1", name: "Demo" });
  });

  it("opens a usable project subscription and approval", async () => {
    const { client } = setup();
    await client.bootstrapScaffold("p1", { designChoice: "auto" }, "first");
    const snapshot = await client.snapshot("p1");
    let revision = snapshot.streamSeq;
    const stop = client.subscribe("p1", revision, (next) => {
      revision = next.streamSeq;
    });
    const gate = snapshot.gates[0];
    expect(
      await client.decide({
        projectId: "p1",
        requestId: gate.requestId,
        gateRunId: gate.gateRunId,
        gate: gate.gate,
        revision: gate.revision,
        etag: gate.etag,
        digest: gate.digest,
        decision: "approve",
        idempotencyKey: "approve",
      }),
    ).toMatchObject({ kind: "recorded" });
    expect(revision).toBeGreaterThan(snapshot.streamSeq);
    expect((await client.snapshot("p1")).gates[0].state).toBe("decided");
    stop();
  });

  it("does not share command receipts across projects", async () => {
    const { client } = setup();
    await client.bootstrapScaffold("p1", { designChoice: "auto" }, "first");
    await expect(client.bootstrapScaffold("p2", { designChoice: "auto" }, "first")).rejects.toThrow(
      "not_bootstrapped",
    );
  });
});

it.each([{ designChoice: null }, { designChoice: "invalid" }, { unexpected: true }])(
  "rejects an invalid scaffold body %j",
  async (body) => {
    const { client } = setup();
    await expect(client.bootstrapScaffold("p1", body as never, "first")).rejects.toThrow("invalid_request");
  },
);

it("keeps bootstrap projects private to the fixture owner", async () => {
  const { storage } = setup();
  const client = bootstrapLinkFixture(storage, createHarness().client, false);
  expect(await client.listProjects()).not.toContainEqual({ projectId: "p1", name: "Demo" });
  await expect(client.snapshot("p1")).rejects.toThrow("project_unavailable");
  await expect(client.bootstrapScaffold("p1", { designChoice: "auto" }, "private")).rejects.toThrow(
    "project_unavailable",
  );
});
