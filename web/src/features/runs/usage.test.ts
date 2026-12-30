import { describe, expect, it } from "vitest";
import type { UsageRecord } from "@/generated/contracts";
import { stepProgress, summarizeUsage } from "./usage";
const receipt = (input: number | null, output: number | null, id: string): UsageRecord => ({
  provider: "test",
  source_namespace: "test",
  provider_call_id: id,
  input_total: input,
  output_total: output,
});
describe("request usage", () => {
  it("keeps missing usage unknown", () =>
    expect(summarizeUsage([null])).toEqual({ used: null, partial: true }));
  it("preserves the known part of partial usage", () =>
    expect(summarizeUsage([[receipt(12, null, "a")], null])).toEqual({ used: 12, partial: true }));
  it("totals complete usage", () =>
    expect(summarizeUsage([[receipt(12, 3, "a")], [receipt(4, 2, "b")]])).toEqual({
      used: 21,
      partial: false,
    }));
  it("preserves a real zero", () =>
    expect(summarizeUsage([[receipt(0, 0, "a")]])).toEqual({ used: 0, partial: false }));
  it("counts duplicate receipts once", () =>
    expect(summarizeUsage([[receipt(12, 3, "a"), receipt(12, 3, "a")]])).toEqual({
      used: 15,
      partial: false,
    }));
  it("includes known input components when the total is missing", () => {
    expect(
      summarizeUsage([[{ ...receipt(null, 4, "a"), input_uncached: 12, cache_read: 3, cache_write: null }]]),
    ).toEqual({ used: 19, partial: true });
  });
  it("prefers the more complete duplicate receipt", () => {
    expect(summarizeUsage([[receipt(12, null, "a"), receipt(12, 3, "a")]])).toEqual({
      used: 15,
      partial: false,
    });
  });
});

it("leaves skipped steps out of both step numbers", () => {
  const step = (skipped: boolean) =>
    ({ stageId: "plan", scope: "request", taskKey: null, skipped, reason: null }) as const;
  const steps = [step(false), step(true), step(false), step(false)];
  expect(stepProgress({ steps, cursor: 0 })).toEqual({ current: 1, total: 3 });
  expect(stepProgress({ steps, cursor: 2 })).toEqual({ current: 2, total: 3 });
  expect(stepProgress({ steps, cursor: 4 })).toEqual({ current: 3, total: 3 });
});
