import { expect, it } from "vitest";
import { createHarness } from "./test-harness";
import { runtimeFixtureSchema } from "./runtime-validation";

it("validates the runtime sample and rejects an invalid quota state", async () => {
  const sample = await createHarness().client.runtime();
  expect(runtimeFixtureSchema.safeParse(sample).success).toBe(true);
  expect(
    runtimeFixtureSchema.safeParse({
      ...sample,
      quota: [{ cli: "codex", state: "bad", lastExhaustedAt: null, lastSucceededAt: null }],
    }).success,
  ).toBe(false);
});
