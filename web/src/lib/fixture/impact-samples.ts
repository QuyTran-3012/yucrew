import type { TestReportView } from "../studio-client";

type TaskImpact = TestReportView["impacts"][number];
type Result = TaskImpact["current"];
const base: Result = {
  state: "ok",
  mode: "map",
  counts: { fixed: 1, checked: 1, broken: 0, unknown: 1, not_checked: 0 },
  places: [
    {
      path: "src/orders/checkout.ts",
      line: 112,
      name: "calculateDiscount",
      state: "fixed",
      reason: "call_updated",
    },
    {
      path: "src/orders/order-summary.ts",
      line: 36,
      name: "calculateDiscount",
      state: "checked",
      reason: "call_fits",
    },
    {
      path: "src/promotions/suggested-offers.ts",
      line: 28,
      name: "calculateDiscount",
      state: "unknown",
      reason: "non_call_reference",
    },
  ],
  reasons: ["front_end_not_checked"],
  tests: ["tests/orders/discount-checkout.test.ts", "tests/orders/refund-discount.test.ts"],
  new_cycles: [],
  truncated: false,
};
const broken: Result = {
  ...base,
  state: "broken",
  counts: { ...base.counts, broken: 1 },
  places: [
    ...base.places,
    {
      path: "src/orders/refunds/refund-discount.ts",
      line: 74,
      name: "calculateDiscount",
      state: "broken",
      reason: "missing_argument",
      action: "repair",
    },
  ],
  code: "impact_unresolved",
};
const returned: Result = {
  ...base,
  counts: { ...base.counts, fixed: 2 },
  places: [
    ...base.places,
    {
      path: "src/orders/refunds/refund-discount.ts",
      line: 74,
      name: "calculateDiscount",
      state: "fixed",
      reason: "call_updated",
    },
  ],
};
const outside: Result = {
  ...base,
  state: "broken",
  counts: { ...base.counts, broken: 1 },
  places: [
    ...base.places,
    {
      path: "src/admin/reports/monthly-discount-report.ts",
      line: 91,
      name: "calculateDiscount",
      state: "broken",
      reason: "missing_argument",
      action: "ask_owner",
    },
  ],
  code: "impact_unresolved",
  new_cycles: [["orders", "discounts", "orders"]],
};
const noMap: Result = {
  ...base,
  mode: "without_map",
  places: [],
  counts: { fixed: 0, checked: 0, broken: 0, unknown: 0, not_checked: 1 },
  state: "not_checked",
  reasons: ["without_map", "cycles_not_checked"],
};
const empty: Result = {
  ...base,
  places: [],
  counts: { fixed: 0, checked: 0, broken: 0, unknown: 0, not_checked: 0 },
  reasons: ["no_confirmed_uses"],
};
const longList: Result = {
  ...base,
  places: Array.from({ length: 100 }, (_, i) => ({
    path: `src/orders/${"deep-directory-".repeat(8)}${i}.ts`,
    line: i + 1,
    name: "calculateDiscount",
    state: "checked" as const,
    reason: "call_fits",
  })),
  counts: { fixed: 0, checked: 100, broken: 0, unknown: 0, not_checked: 0 },
};
export const impactSamples = {
  longList,
  good: base,
  missed: broken,
  returned,
  outside,
  none: noMap,
  empty,
} satisfies Record<string, Result>;
export function fixtureImpact(requestKey: string, taskKey: string | null): TaskImpact[] {
  const samples: Record<string, keyof typeof impactSamples> = {
    "REQ-073": "longList",
    "REQ-074": "good",
    "REQ-075": "missed",
    "REQ-076": "returned",
    "REQ-077": "none",
    "REQ-078": "outside",
    "REQ-079": "empty",
  };
  const sample = samples[requestKey];
  if (!sample || !taskKey) return [];
  return [
    {
      taskKey,
      currentReturned: sample === "missed",
      previousReturned: sample === "returned",
      relatedTests: sample === "none" ? null : { executed: 8, passed: 8, failed: 0, skipped: 0 },
      current: structuredClone(impactSamples[sample]),
      previous: sample === "returned" ? structuredClone(broken) : null,
    },
  ];
}
