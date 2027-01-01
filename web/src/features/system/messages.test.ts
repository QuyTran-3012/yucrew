import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { expect, it } from "vitest";
import { errorMessage } from "./messages";

it("translates every system server error code in both languages", () => {
  const files = [
    "api/system.py",
    "ops/loop.py",
    "ops/docker.py",
    "ops/store.py",
    "admin/backup.py",
    "admin/backup_jobs.py",
    "admin/restore.py",
  ];
  const codes = new Set<string>();
  for (const file of files) {
    const source = readFileSync(resolve(process.cwd(), "../backend/aegisflow", file), "utf8");
    for (const match of source.matchAll(
      /(?:ApiError\(\d+,\s*|Conflict\(|ManagerError\(|code=|payload\.get\("code",\s*|row\["code"\] or\s*)"([a-z_]+)"/g,
    )) {
      codes.add(match[1]);
    }
  }
  for (const code of [
    "backup_no_space",
    "backup_failed",
    "backup_check_failed",
    "timer_offline",
    "restore_checks_required",
    "restore_failed",
    "restore_not_found",
    "timer_interrupted",
  ])
    codes.add(code);
  expect(codes.size).toBeGreaterThan(0);
  for (const code of codes) {
    expect(
      errorMessage(code, (vi) => vi),
      `${code} vi`,
    ).not.toBe(errorMessage("unknown", (vi) => vi));
    expect(
      errorMessage(code, (_vi, en) => en),
      `${code} en`,
    ).not.toBe(errorMessage("unknown", (_vi, en) => en));
  }
});

it.each([
  "backup_no_space",
  "backup_failed",
  "backup_check_failed",
  "timer_offline",
  "restore_checks_required",
  "restore_failed",
  "restore_not_found",
  "timer_interrupted",
  "not_supported",
  "owner_required",
  "precondition_required",
  "cleanup_changed",
  "manager_offline",
  "stale_revision",
  "already_running",
  "idempotency_conflict",
  "expired",
  "not_found",
  "docker_error",
  "schema_revision_mismatch",
  "missing_blob",
  "key_file_unreadable",
  "reconciliation_required",
  "response_lost",
] as const)("provides an actionable translation for API code %s", (code) => {
  const unknown = errorMessage("unknown", (vi, en) => `${vi} ${en}`);
  expect(errorMessage(code, (vi, en) => `${vi} ${en}`)).not.toBe(unknown);
});
