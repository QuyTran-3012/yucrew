import { expect, it } from "vitest";
import { createHarness } from "./test-harness";
import { reduce } from "./reducer";
import { etag } from "./state";
import { newestCheck, objectsFromArtifacts, place } from "./design-threads";

it("rejects an empty comment before checking the digest", async () => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const gate = snapshot.gates.find((g) => g.gate === "design" && g.state === "pending")!;
  expect(
    await h.client.openDesignThread({
      projectId: h.projectId,
      requestId: gate.requestId,
      idempotencyKey: "open",
      digest: "old",
      targetKind: "node",
      targetId: "missing",
      body: " ",
    }),
  ).toEqual({ kind: "blocked", reasons: ["invalid_comment"] });
});

it("checks stale digest, target, and approval in order", async () => {
  const h = createHarness();
  const s = await h.client.snapshot(h.projectId);
  const g = s.gates.find((v) => v.gate === "design" && v.state === "pending")!;
  const base = {
    projectId: h.projectId,
    requestId: g.requestId,
    idempotencyKey: "x",
    digest: "old",
    targetKind: "node" as const,
    targetId: "missing",
    body: "Comment",
  };
  expect((await h.client.openDesignThread(base)).kind).toBe("stale");
  expect(
    await h.client.openDesignThread({ ...base, digest: newestCheck(s, g.requestId)!.data.sha256 }),
  ).toEqual({ kind: "blocked", reasons: ["design_target_invalid"] });
});

it("persists threads, blocks approval, replays keys, and removes the blocker on close", async () => {
  const h = createHarness();
  const s = await h.client.snapshot(h.projectId);
  const g = s.gates.find((v) => v.gate === "design" && v.state === "pending")!;
  const artifact = s.artifacts.findLast(
    (a) => a.data.request_id === g.requestId && a.content.kind === "prototype",
  )!;
  if (artifact.content.kind !== "prototype") throw new Error("missing prototype");
  const input = {
    projectId: h.projectId,
    requestId: g.requestId,
    idempotencyKey: "open",
    digest: newestCheck(s, g.requestId)!.data.sha256,
    targetKind: "component" as const,
    targetId: artifact.content.value.components.created[0].name,
    body: "Comment",
  };
  const opened = await h.client.openDesignThread(input);
  expect(opened.kind).toBe("recorded");
  expect(await h.secondTab().openDesignThread(input)).toEqual(opened);
  const threads = await h.secondTab().designThreads(h.projectId, g.requestId);
  expect(threads).toHaveLength(1);
  expect(threads[0].place.state).toBe("same");
  expect(
    (await h.secondTab().snapshot(h.projectId)).gates.find((v) => v.gateRunId === g.gateRunId)!.blockers,
  ).toContain("design_threads_open");
  const decision = {
    projectId: h.projectId,
    requestId: g.requestId,
    gateRunId: g.gateRunId,
    gate: g.gate,
    revision: g.revision,
    etag: g.etag,
    digest: g.digest,
    idempotencyKey: "decision",
    decision: "approve" as const,
  };
  expect(await h.client.decide(decision)).toMatchObject({
    kind: "blocked",
    reasons: expect.arrayContaining(["design_threads_open"]),
  });
  const close = {
    projectId: h.projectId,
    requestId: g.requestId,
    threadId: threads[0].id,
    revision: 1,
    etag: etag(threads[0].id, 1),
    idempotencyKey: "close",
    reason: "Done",
  };
  expect(await h.client.closeDesignThread({ ...close, revision: 2 })).toMatchObject({ kind: "stale" });
  expect(await h.client.closeDesignThread({ ...close, reason: " " })).toEqual({
    kind: "blocked",
    reasons: ["reason_required"],
  });
  expect((await h.client.closeDesignThread(close)).kind).toBe("recorded");
  expect(
    (await h.client.snapshot(h.projectId)).gates.find((v) => v.gateRunId === g.gateRunId)!.blockers,
  ).not.toContain("design_threads_open");
  expect(
    (
      await h.client.closeDesignThread({
        ...close,
        idempotencyKey: "again",
        revision: 2,
        etag: etag(threads[0].id, 2),
      })
    ).kind,
  ).toBe("stale");
});

it("rebases same, renamed, and ambiguous components using artifact objects", () => {
  const h = createHarness();
  return h.client.snapshot(h.projectId).then((s) => {
    const artifact = s.artifacts.find((a) => a.content.kind === "prototype")!;
    if (artifact.content.kind !== "prototype") throw new Error("missing prototype");
    const old = structuredClone(artifact);
    if (old.content.kind !== "prototype") throw new Error("missing prototype");
    old.content.value.components.created = [{ name: "Old", path: "src/view.ts" }];
    const next = structuredClone(old);
    if (next.content.kind !== "prototype") throw new Error("missing prototype");
    const thread = {
      requestId: "r",
      id: "t",
      targetKind: "component" as const,
      targetId: "Old",
      openedDigest: "d",
      body: "b",
      createdAt: "now",
      status: "open" as const,
      revision: 1,
      closedAt: null,
      closeReason: null,
    };
    const original = objectsFromArtifacts([old]);
    expect(place(thread, original, original)).toMatchObject({ state: "same", targetId: "Old" });
    next.content.value.components.created = [{ name: "New", path: "src/view.ts" }];
    expect(place(thread, original, objectsFromArtifacts([next]))).toMatchObject({
      state: "renamed",
      targetId: "New",
    });
    next.content.value.components.created.push({ name: "Other", path: "src/view.ts" });
    expect(place(thread, original, objectsFromArtifacts([next]))).toMatchObject({
      state: "check",
      candidates: ["New", "Other"],
    });
  });
});

it("blocks offline and gaps and allows request changes with an open thread", async () => {
  const h = createHarness();
  const s = await h.client.snapshot(h.projectId);
  const g = s.gates.find((v) => v.gate === "design" && v.state === "pending")!;
  const artifact = s.artifacts.findLast(
    (a) => a.data.request_id === g.requestId && a.content.kind === "prototype",
  )!;
  if (artifact.content.kind !== "prototype") throw new Error("missing prototype");
  const input = {
    projectId: h.projectId,
    requestId: g.requestId,
    idempotencyKey: "open",
    digest: newestCheck(s, g.requestId)!.data.sha256,
    targetKind: "component" as const,
    targetId: artifact.content.value.components.created[0].name,
    body: "Comment",
  };
  h.setOffline(true);
  expect(await h.client.openDesignThread(input)).toMatchObject({ kind: "blocked", reasons: ["offline"] });
  h.setOffline(false);
  expect((await h.client.openDesignThread(input)).kind).toBe("recorded");
  expect(
    (
      await h.client.decide({
        projectId: h.projectId,
        requestId: g.requestId,
        gateRunId: g.gateRunId,
        gate: g.gate,
        revision: g.revision,
        etag: g.etag,
        digest: g.digest,
        idempotencyKey: "changes",
        decision: "request_changes",
        comment: "Revise",
      })
    ).kind,
  ).toBe("recorded");
  const tab = h.secondTab();
  const snap = await tab.snapshot(h.projectId);
  const unsubscribe = tab.subscribe(h.projectId, snap.streamSeq, () => {});
  await h.createStreamGap();
  expect(await tab.openDesignThread({ ...input, idempotencyKey: "gap" })).toMatchObject({
    kind: "blocked",
    reasons: ["stream_gap"],
  });
  unsubscribe();
});

it("rejects opening against an approved digest and invalid text", async () => {
  const h = createHarness();
  const s = await h.client.snapshot(h.projectId);
  const g = s.gates.find((v) => v.gate === "design" && v.state === "pending")!;
  const artifact = s.artifacts.findLast(
    (a) => a.data.request_id === g.requestId && a.content.kind === "prototype",
  )!;
  if (artifact.content.kind !== "prototype") throw new Error("missing prototype");
  const digest = newestCheck(s, g.requestId)!.data.sha256;
  const input = {
    projectId: h.projectId,
    requestId: g.requestId,
    idempotencyKey: "open",
    digest,
    targetKind: "component" as const,
    targetId: artifact.content.value.components.created[0].name,
    body: "Comment",
  };
  expect((await h.client.openDesignThread({ ...input, body: "x".repeat(4001) })).kind).toBe("blocked");
  const decision = s.gates.find((v) => v.approval?.decision === "approved")!.approval!;
  g.approval = { ...decision, gate: "design", digest, request_id: g.requestId };
  expect(
    reduce(s, {
      operation: "open-design-thread",
      input,
      at: "2026-12-23T08:00:00Z",
      id: "id",
      actor: "owner",
    }).result,
  ).toEqual({ kind: "blocked", reasons: ["not_applicable"] });
});

it("opens a comment with the digest the design gate shows", async () => {
  const h = createHarness();
  const s = await h.client.snapshot(h.projectId);
  const gates = s.gates.filter((v) => v.gate === "design" && v.state === "pending");
  expect(gates.length).toBeGreaterThan(0);
  for (const g of gates) expect(newestCheck(s, g.requestId)!.data.sha256).toBe(g.digest);
});
