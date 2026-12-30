import { expect, it } from "vitest";
import { createHarness } from "./test-harness";

it("changes the digest when an included request revision changes and leaves state unchanged for stale input", async () => {
  const h = createHarness();
  const preview = await h.client.pausePreview(h.projectId);
  expect(preview.requests.length + preview.inProgress.length).toBeGreaterThan(0);
  const request = preview.requests[0];
  expect(request).toBeDefined();
  const versioned = (await h.client.snapshot(h.projectId)).requests.find(
    (item) => item.data.request_id === request!.id,
  )!;
  const changed = await h.client.control({
    projectId: h.projectId,
    requestId: request!.id,
    revision: request!.revision,
    etag: versioned.etag,
    action: "pause",
    idempotencyKey: "pause-before-stale",
  });
  expect(changed.kind).toBe("recorded");
  const next = await h.client.pausePreview(h.projectId);
  expect(next.digest).not.toBe(preview.digest);
  const before = await h.client.snapshot(h.projectId);
  const stale = await h.client.pauseAll({
    projectId: h.projectId,
    digest: preview.digest,
    idempotencyKey: "stale-pause",
  });
  expect(stale.kind).toBe("stale");
  expect((await h.client.snapshot(h.projectId)).streamSeq).toBe(before.streamSeq);
});

it("changes the digest when a new active request joins the preview", async () => {
  const h = createHarness();
  const before = await h.client.pausePreview(h.projectId);
  const created = await h.client.createRequest({
    projectId: h.projectId,
    idempotencyKey: "pause-list-change",
    title: "New active request",
    workflow: "small-change",
    touchesUi: false,
    touchesBackend: false,
    hasApprovedBaseline: false,
    draft: false,
  });
  expect(created.kind).toBe("recorded");
  const after = await h.client.pausePreview(h.projectId);
  expect(after.digest).not.toBe(before.digest);
});

it("returns the same result for a repeated idempotency key", async () => {
  const h = createHarness();
  const preview = await h.client.pausePreview(h.projectId);
  const input = { projectId: h.projectId, digest: preview.digest, idempotencyKey: "same-pause-key" };
  h.dropNextResponse();
  await expect(h.client.pauseAll(input)).rejects.toThrow("response_lost");
  const second = await h.client.pauseAll(input);
  const repeated = await h.secondTab().pauseAll(input);
  expect(second).toEqual(repeated);
  expect(second.kind).toBe("recorded");
  const snapshot = await h.client.snapshot(h.projectId);
  expect(snapshot.requests.some((request) => request.data.status === "paused")).toBe(true);
});
