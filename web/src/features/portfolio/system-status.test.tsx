import { describe, expect, it, vi } from "vitest";
import { healthReason, healthMessages } from "./health-messages";
import { formatProjectLimit } from "./system-status";

describe("system health text", () => {
  it("translates every backend reason in both languages", () => {
    const codes = [
      "worker_lost",
      "worker_never",
      "paused",
      "unclaimed",
      "ready",
      "waiting",
      "none",
      "limit_reached",
      "usage_unknown",
      "no_limit",
      "near_limit",
      "within_limit",
      "no_binding",
      "operations_failed",
      "operation_failed",
      "no_operation",
      "failed",
      "unknown",
      "worker_silent",
      "no_enabled_cli",
      "cli_unusable",
      "quota_wait",
      "disk_low",
      "not_configured",
      "skill_unavailable",
      "no_run",
      "passed",
      "evaluation_failed",
      "learning_overdue",
      "no_knowledge",
      "no_attempt",
      "infrastructure_error",
      "source_unavailable",
    ];
    for (const locale of ["en", "vi"] as const)
      for (const code of codes) expect(healthMessages[locale].reasons).toHaveProperty(code);
  });
  it("formats every backend group and code pair in both languages", () => {
    vi.setSystemTime(new Date("2026-12-26T17:31:00Z"));
    const cases: [string, string, Record<string, string | number | null>][] = [
      ["workflow", "worker_lost", { lastSeenAt: "2026-12-26T14:31:00Z" }],
      ["workflow", "worker_never", {}],
      ["workflow", "paused", { running: 1, queued: 2 }],
      ["workflow", "unclaimed", { count: 1 }],
      ["workflow", "ready", { running: 2, queued: 1 }],
      ["approvals", "waiting", { count: 2, oldestAt: "2026-12-26T14:31:00Z" }],
      ["approvals", "none", {}],
      ["cost", "limit_reached", { percent: 100 }],
      ["cost", "usage_unknown", {}],
      ["cost", "no_limit", {}],
      ["cost", "near_limit", { percent: 86 }],
      ["cost", "within_limit", { percent: 54 }],
      ["github", "no_binding", {}],
      ["github", "operations_failed", {}],
      ["github", "operation_failed", {}],
      ["github", "ready", { lastCheckedAt: "2026-12-26T13:58:00Z" }],
      ["templates", "no_operation", {}],
      ["templates", "failed", {}],
      ["templates", "unknown", {}],
      ["templates", "ready", {}],
      ["cli", "worker_silent", {}],
      ["cli", "no_enabled_cli", {}],
      ["cli", "cli_unusable", { count: 1 }],
      ["cli", "quota_wait", { count: 1, nextTryAt: "2026-12-26T14:31:00Z" }],
      ["cli", "ready", { count: 3 }],
      ["sandbox", "disk_low", { used: 2, total: 4 }],
      ["sandbox", "worker_silent", { used: 2, total: 4 }],
      ["sandbox", "ready", { used: 2, total: 4 }],
      ["rules_skills", "not_configured", {}],
      ["rules_skills", "skill_unavailable", { skills: 12, unavailable: 1 }],
      ["rules_skills", "ready", { skills: 12, unavailable: 0 }],
      ["evaluation", "no_run", {}],
      ["evaluation", "passed", {}],
      ["evaluation", "evaluation_failed", {}],
      ["knowledge", "learning_overdue", { count: 1 }],
      ["knowledge", "no_knowledge", {}],
      ["knowledge", "ready", { sources: 2, runs: 3 }],
      ["quality", "no_attempt", {}],
      ["quality", "infrastructure_error", { count: 1 }],
      ["quality", "ready", { count: 10 }],
      ["quality", "source_unavailable", {}],
    ];
    for (const locale of ["en", "vi"] as const) {
      for (const [group, code, params] of cases) {
        const result = healthReason(locale, group, code, params);
        expect(result).not.toMatch(/undefined|null|: [^,.]+T\d{2}:|\d{4}-\d{2}-\d{2}T/);
        expect(result).not.toContain(`: ${params.count}`);
      }
    }
    vi.useRealTimers();
  });

  it("uses the exact human sentences for representative reasons", () => {
    vi.setSystemTime(new Date("2026-12-26T17:31:00Z"));
    expect(healthReason("en", "approvals", "waiting", { count: 6, oldestAt: "2026-12-26T14:31:00Z" })).toBe(
      "6 wait for you, oldest 3 hours",
    );
    expect(healthReason("en", "workflow", "ready", { running: 2, queued: 1 })).toBe("2 running, 1 queued");
    expect(healthReason("en", "workflow", "ready", { running: 0, queued: 2 })).toBe("0 running, 2 queued");
    // Câu phải nói ra điều đang hỏng, không chỉ con số.
    expect(healthReason("en", "workflow", "paused", { running: 1, queued: 2 })).toBe(
      "Paused: 1 running, 2 queued",
    );
    expect(healthReason("en", "sandbox", "disk_low", { used: 2, total: 4 })).toBe("Disk space is low.");
    expect(healthReason("vi", "sandbox", "worker_silent", { used: 2, total: 4 })).toBe(
      "Worker không báo trạng thái.",
    );
    expect(healthReason("en", "sandbox", "ready", { used: 2, total: 4 })).toBe("2 of 4 slots in use");
    expect(healthReason("en", "cli", "ready", { count: 3 })).toBe("3 accounts ready");
    expect(healthReason("en", "cli", "quota_wait", { count: 1, nextTryAt: "2026-12-26T14:31:00" })).toBe(
      "1 request waits for quota, next try Dec 26, 2:31 PM",
    );
    expect(healthReason("en", "cost", "within_limit", { percent: 54 })).toBe("54% of today's limit");
    expect(healthReason("en", "rules_skills", "ready", { skills: 12, unavailable: 0 })).toBe(
      "12 skills, all available",
    );
    expect(healthReason("en", "github", "ready", { lastCheckedAt: "2026-12-26T13:58:00" })).toBe(
      "Last checked Dec 26, 1:58 PM",
    );
    expect(healthReason("en", "quality", "ready", { count: 10 })).toBe("Last 10 checks finished");
    expect(healthReason("en", "future", "future_code", {})).toBe("future_code");
  });
  it("formats equal, ranged and missing limits", () => {
    expect(formatProjectLimit(100, 100, "en")).toBe("100");
    expect(formatProjectLimit(100, 200, "en")).toBe("100 – 200");
    expect(formatProjectLimit(null, null, "en")).toBe("No limit");
  });
});
