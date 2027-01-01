import { expect, it } from "vitest";
import { en, common } from "./en";
import { vi } from "./vi";
import * as overview from "@/features/overview/messages";
import * as requests from "@/features/requests/messages";
import * as approvals from "@/features/approvals/messages";
import * as runs from "@/features/runs/messages";
import * as runtime from "@/features/runtime/messages";
import * as repositories from "@/features/repositories/messages";
import { blockedReasons } from "@/lib/studio-client";
it("keeps feature keys distinct and namespaced", () => {
  const groups = { overview, requests, approvals, runs, repositories, runtime };
  const all: string[] = Object.keys(common);
  for (const [prefix, messages] of Object.entries(groups)) {
    expect(Object.keys(messages.en).sort()).toEqual(Object.keys(messages.vi).sort());
    for (const key of Object.keys(messages.en)) {
      expect(key.startsWith(`${prefix}.`)).toBe(true);
      expect(all).not.toContain(key);
      all.push(key);
    }
  }
});
it("provides nonempty translations", () => {
  expect(Object.keys(vi).sort()).toEqual(Object.keys(en).sort());
  const allowed = new Set([
    "agents.title",
    "manager",
    "library",
    "repositories.prShort",
    "repositories.map.commit",
  ]);
  for (const key of Object.keys(en) as (keyof typeof en)[]) {
    const a = en[key];
    const b = vi[key];
    if (typeof a === "string" && typeof b === "string") {
      expect(a.trim()).not.toBe("");
      expect(b.trim()).not.toBe("");
      if (!allowed.has(key)) expect(a).not.toBe(b);
    } else {
      expect(JSON.stringify(a)).not.toContain('""');
      expect(JSON.stringify(b)).not.toContain('""');
    }
  }
});
it("translates every blocked reason in each reason table", () => {
  for (const reason of blockedReasons) {
    for (const locale of ["en", "vi"] as const) {
      expect(Object.keys(approvals[locale])).toContain(`approvals.block.${reason}`);
      expect(Object.keys(runs[locale])).toContain(`runs.block.${reason}`);
      expect(Object.keys(repositories[locale])).toContain(`repositories.reason.${reason}`);
    }
  }
});
it("translates stale revisions in command reason tables", () => {
  expect(blockedReasons).toContain("stale_revision");
  for (const locale of ["en", "vi"] as const) {
    expect(Object.keys(approvals[locale])).toContain("approvals.block.stale_revision");
    expect(Object.keys(runs[locale])).toContain("runs.block.stale_revision");
    expect(Object.keys(repositories[locale])).toContain("repositories.reason.stale_revision");
  }
});
