import { expect, it } from "vitest";
import { createHarness } from "./test-harness";

it("saves dependencies with a new revision and refuses a cycle", async () => {
  const h = createHarness();
  for (const name of ["First", "Second"]) {
    const result = await h.client.createRequest({
      projectId: h.projectId,
      idempotencyKey: name,
      title: name,
      workflow: "small-change",
      touchesUi: false,
      draft: true,
    });
    expect(result.kind).toBe("recorded");
  }
  const snapshot = await h.client.snapshot(h.projectId);
  const first = snapshot.requests.find((row) => row.title === "First")!;
  const second = snapshot.requests.find((row) => row.title === "Second")!;
  const a = first.data.request_id;
  const b = second.data.request_id;
  const before = await h.client.dependencies(h.projectId, a);
  const saved = await h.client.replaceDependencies({
    projectId: h.projectId,
    requestId: a,
    needs: [b],
    seenRevision: before.revision,
    etag: first.etag,
    idempotencyKey: "first",
  });
  expect(saved.kind).toBe("recorded");
  expect((await h.client.dependencies(h.projectId, a)).revision).toBeGreaterThan(before.revision);
  const other = await h.client.dependencies(h.projectId, b);
  const cycle = await h.client.replaceDependencies({
    projectId: h.projectId,
    requestId: b,
    needs: [a],
    seenRevision: other.revision,
    etag: second.etag,
    idempotencyKey: "second",
  });
  expect(cycle).toMatchObject({ kind: "blocked", reasons: ["dependency_cycle"] });
});

it("creates one draft for a review remark across repeated commands", async () => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const artifact = snapshot.artifacts.find(
    (a) => a.content.kind === "review" && a.content.value.follow_up.length > 0,
  )!;
  expect(artifact).toBeDefined();
  const source = snapshot.requests.find((r) => r.data.request_id === artifact.data.request_id)!;
  const listing = await h.client.followUps(h.projectId, source.data.request_id);
  expect(listing.items.length).toBeGreaterThan(0);
  const input = {
    projectId: h.projectId,
    requestId: source.data.request_id,
    key: listing.items[0].key,
    etag: source.etag,
  };
  const first = await h.client.createFollowUp({ ...input, idempotencyKey: "draft-one" });
  const second = await h.client.createFollowUp({ ...input, idempotencyKey: "draft-two" });
  expect(first.kind).toBe("recorded");
  expect(second).toEqual(first);
  expect((await h.client.followUps(h.projectId, source.data.request_id)).items[0].created).not.toBeNull();
});

it("reports another open request with matching plan paths", async () => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const candidates = snapshot.requests.filter(
    (r) => !r.draft && !["merged", "cancelled", "failed"].includes(r.data.status) && r.plans.length,
  );
  const paths = (r: (typeof candidates)[number]) =>
    r.plans.at(-1)!.data.tasks.flatMap((t) => t.allowed_files);
  const pair = candidates.flatMap((a) =>
    candidates
      .filter((b) => b !== a && paths(a).some((path) => paths(b).includes(path)))
      .map((b) => [a, b] as const),
  )[0];
  expect(pair).toBeDefined();
  const conflicts = await h.client.conflicts(h.projectId, pair[0].data.request_id);
  expect(conflicts.items.some((r) => r.id === pair[1].data.request_id && r.filesCount > 0)).toBe(true);
});

it("shares dependency changes between fixture clients", async () => {
  const h = createHarness();
  for (const name of ["First shared", "Second shared"]) {
    expect(
      (
        await h.client.createRequest({
          projectId: h.projectId,
          idempotencyKey: name,
          title: name,
          workflow: "small-change",
          touchesUi: false,
          draft: true,
        })
      ).kind,
    ).toBe("recorded");
  }
  const snapshot = await h.client.snapshot(h.projectId);
  const a = snapshot.requests.find((row) => row.title === "First shared")!;
  const b = snapshot.requests.find((row) => row.title === "Second shared")!;
  const second = h.secondTab();
  const written = await h.client.replaceDependencies({
    projectId: h.projectId,
    requestId: a.data.request_id,
    etag: a.etag,
    seenRevision: a.revision,
    needs: [b.data.request_id],
    idempotencyKey: "shared",
  });
  expect(written.kind).toBe("recorded");
  expect((await second.dependencies(h.projectId, b.data.request_id)).neededBy.map((row) => row.id)).toContain(
    a.data.request_id,
  );
  expect(
    await second.replaceDependencies({
      projectId: h.projectId,
      requestId: b.data.request_id,
      etag: b.etag,
      seenRevision: b.revision,
      needs: [a.data.request_id],
      idempotencyKey: "cycle",
    }),
  ).toMatchObject({ kind: "blocked", reasons: ["dependency_cycle"] });
});

it("creates one draft when two clients act on the same remark at once", async () => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const artifact = snapshot.artifacts.find(
    (a) => a.content.kind === "review" && a.content.value.follow_up.length > 0,
  )!;
  const source = snapshot.requests.find((r) => r.data.request_id === artifact.data.request_id)!;
  const item = (await h.client.followUps(h.projectId, source.data.request_id)).items[0];
  const input = {
    projectId: h.projectId,
    requestId: source.data.request_id,
    etag: source.etag,
    key: item.key,
  };
  const [a, b] = await Promise.all([
    h.client.createFollowUp({ ...input, idempotencyKey: "concurrent-a" }),
    h.secondTab().createFollowUp({ ...input, idempotencyKey: "concurrent-b" }),
  ]);
  expect(a.kind).toBe("recorded");
  expect(b).toEqual(a);
  expect((await h.client.snapshot(h.projectId)).requests.filter((r) => r.title === item.title)).toHaveLength(
    1,
  );
});

it("warns when a glob and a file can overlap", async () => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const candidates = snapshot.requests.filter(
    (r) => !r.draft && !["merged", "cancelled", "failed"].includes(r.data.status) && r.plans.length,
  );
  const [a, b] = candidates;
  a.plans.at(-1)!.data.tasks[0].allowed_files = ["src/**/*.ts"];
  b.plans.at(-1)!.data.tasks[0].allowed_files = ["src/notes/example.ts"];
  const { fixtureConflicts } = await import("./portfolio-conflicts");
  expect(
    fixtureConflicts(snapshot, a.data.request_id, new Map()).items.some(
      (item) => item.id === b.data.request_id,
    ),
  ).toBe(true);
});

it("blocks dependency writes when the fixture stream has a gap", async () => {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const source = snapshot.requests[0];
  const stop = h.client.subscribe(h.projectId, snapshot.streamSeq, () => {});
  await h.createStreamGap();
  expect(
    await h.client.replaceDependencies({
      projectId: h.projectId,
      requestId: source.data.request_id,
      etag: source.etag,
      seenRevision: source.revision,
      needs: [],
      idempotencyKey: "gap",
    }),
  ).toMatchObject({ kind: "blocked", reasons: ["stream_gap"] });
  stop();
});
