import { expect, it } from "vitest";
import { words } from "./skill-add-messages";

it("translates every search error code in both languages", () => {
  const codes = [
    "link_not_supported",
    "not_found",
    "private_repository",
    "too_large",
    "rate_limited",
    "network_error",
    "nothing_found",
    "no_account",
    "budget",
    "ticket_invalid",
    "skill_limit",
    "dangerous",
    "same_name",
    "mcp_not_supported",
    "stale_revision",
    "cancelled",
    "unsafe_archive",
  ];
  for (const locale of ["en", "vi"] as const) {
    for (const code of codes) expect(words[locale].codes).toHaveProperty(code);
  }
});

it("translates error codes emitted by the skill server", async () => {
  const { readFileSync, readdirSync } = await import("node:fs");
  const root = "../backend/aegisflow/skills_import";
  const sources = readdirSync(root)
    .filter((name) => name.endsWith(".py"))
    .map((name) => readFileSync(`${root}/${name}`, "utf8"));
  sources.push(readFileSync("../backend/aegisflow/api/skill_searches.py", "utf8"));
  sources.push(readFileSync("../backend/aegisflow/delivery/github_api.py", "utf8"));
  const codes = sources.flatMap((source) =>
    Array.from(
      source.matchAll(/(?:ImportFailure\(|GitHubFailed\(|fail\(|ApiError\(\d+,\s*|code\s*=\s*)"([a-z_]+)"/g),
      (match) => match[1],
    ),
  );
  expect(codes.length).toBeGreaterThan(0);
  for (const locale of ["en", "vi"] as const) {
    for (const code of codes) expect(words[locale].codes, code).toHaveProperty(code);
  }
});
