import { describe, expect, it } from "vitest";
import { averageUsage } from "./metrics";

describe("averageUsage", () => {
  it("excludes unknown values and preserves real zero", () => {
    expect(
      averageUsage([
        { used: null, partial: true },
        { used: 0, partial: false },
      ]),
    ).toEqual({
      mean: 0,
      reported: 1,
      total: 2,
      partial: false,
    });
  });
  it("reports partial known usage and no data when all are unknown", () => {
    expect(
      averageUsage([
        { used: 20, partial: true },
        { used: 10, partial: false },
      ]),
    ).toEqual({
      mean: 15,
      reported: 2,
      total: 2,
      partial: true,
    });
    expect(averageUsage([{ used: null, partial: true }])).toEqual({
      mean: null,
      reported: 0,
      total: 1,
      partial: false,
    });
  });
});

it("counts REQ-072 as having a repeated attempt after verification", async () => {
  const { createHarness } = await import("@/lib/fixture/test-harness");
  const { firstPass } = await import("./metrics");
  const harness = createHarness();
  const snapshot = await harness.client.snapshot(harness.projectId);
  const request = snapshot.requests.find((value) => value.data.key === "REQ-072");
  expect(request).toBeDefined();
  const selected = {
    ...snapshot,
    requests: snapshot.requests.filter((value) => value.data.key === "REQ-072"),
  };
  expect(firstPass(selected)).toEqual({ passed: 0, total: 1 });
  expect(firstPass({ ...snapshot, requests: [] })).toEqual({ passed: 0, total: 0 });
});
