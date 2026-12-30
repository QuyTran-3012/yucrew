import { expect, it } from "vitest";
import { createHarness } from "./test-harness";
import { validateSnapshot } from "./validation";
import { seed } from "./dataset";
it("measures seed validation and snapshot reads", async () => {
  const validationStart = performance.now();
  expect(validateSnapshot(seed)).toBe(true);
  const validationMs = performance.now() - validationStart;
  const h = createHarness();
  await h.client.createRequest({
    projectId: h.projectId,
    idempotencyKey: "benchmark",
    title: "Measure note list reads",
    workflow: "small-change",
    touchesUi: false,
  });
  const samples: number[] = [];
  for (let n = 0; n < 10; n++) {
    const start = performance.now();
    await h.client.snapshot(h.projectId);
    samples.push(performance.now() - start);
  }
  console.info(
    JSON.stringify({
      measurement: "seed-read",
      node: process.version,
      validationMs: Number(validationMs.toFixed(2)),
      maxReadMs: Number(Math.max(...samples).toFixed(2)),
      meanReadMs: Number((samples.reduce((a, b) => a + b, 0) / samples.length).toFixed(2)),
    }),
  );
  expect(samples).toHaveLength(10);
});
