import { afterAll, beforeAll, expect, it, vi } from "vitest";
import { repositoryClientContract, studioClientContract } from "../studio-client.contract.test";
import { createTestServer } from "./test-server";

const server = createTestServer();
beforeAll(() => server.start());
afterAll(() => server.stop());
studioClientContract(() => server.harness());
repositoryClientContract(() => server.harness());

it("delivers another tab's event without a reload", async () => {
  const h = await server.harness();
  const snapshot = await h.client.snapshot(h.projectId);
  const delivered = new Promise<number>((resolve) => {
    h.client.subscribe(h.projectId, snapshot.streamSeq, (next) => resolve(next.streamSeq));
  });
  await h.secondTab().createRequest({
    projectId: h.projectId,
    idempotencyKey: "other-tab-event",
    title: "Request",
    workflow: "small-change",
    touchesUi: false,
  });
  expect(await delivered).toBe(snapshot.streamSeq + 1);
});

// Máy chủ kiểm lại phiên mỗi 15 giây, nên hạn chung 20 giây không đủ khi máy bận.
it("ends the other tab stream once after logout", async () => {
  const h = await server.harness();
  const snapshot = await h.client.snapshot(h.projectId);
  const ended = server.sessionEnded();
  h.client.subscribe(h.projectId, snapshot.streamSeq, () => {});
  await server.logout();
  expect(await ended).toBe(1);
  await expect(h.client.snapshot(h.projectId)).rejects.toThrow("session_required");
  expect(server.endedCount()).toBe(1);
}, 45000);

it("ends the tab whose stream opens only after logout", async () => {
  const h = await server.harness();
  const snapshot = await h.client.snapshot(h.projectId);
  const ended = server.sessionEnded();
  await server.logout();
  h.client.subscribe(h.projectId, snapshot.streamSeq, () => {});
  expect(await ended).toBe(1);
});

it.each([
  ["the browser resumes with Last-Event-ID", false],
  ["the client opens a new connection", true],
])("gets every event once when cut while events are written: %s", async (_name, final) => {
  const h = await server.harness();
  const { streamSeq: first } = await h.client.snapshot(h.projectId);
  const shown: number[] = [];
  const stop = h.client.subscribe(h.projectId, first, (next) => shown.push(next.streamSeq));
  let writing = true;
  let written = 0;
  const writer = (async () => {
    while (writing) {
      await server.writeReversed(h.projectId);
      written += 2;
    }
  })();
  try {
    for (let cut = 0; cut < 3; cut++) {
      const seen = server.received.length;
      await vi.waitFor(() => expect(server.received.length).toBeGreaterThan(seen + 4), 10000);
      server.cutStreams(final);
    }
    const seen = server.received.length;
    await vi.waitFor(() => expect(server.received.length).toBeGreaterThan(seen + 4), 10000);
  } finally {
    writing = false;
    await writer;
  }
  const last = first + written;
  await vi.waitFor(() => expect(shown.at(-1)).toBe(last), 10000);
  await vi.waitFor(() => expect(server.received.at(-1)).toBe(last), 10000);
  stop();
  expect(shown).toEqual([...shown].sort((a, b) => a - b));
  if (final) {
    // Kết nối mới bắt đầu từ snapshot vừa tải, nên chỗ nhảy số phải đúng bằng số của snapshot đó.
    expect(server.openedAfter).toHaveLength(4);
    server.received.forEach((seq, index) => {
      const previous = index ? server.received[index - 1] : first;
      expect(seq).toBeGreaterThan(previous);
      if (seq !== previous + 1) expect(server.openedAfter).toContain(seq - 1);
    });
  } else {
    expect(server.openedAfter).toEqual([first]);
    expect(server.received).toEqual(Array.from({ length: written }, (_, index) => first + index + 1));
  }
});
