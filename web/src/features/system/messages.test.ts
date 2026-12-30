import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { expect, it } from "vitest";
import { errorMessage } from "./messages";

it("translates every system server error code in both languages", () => {
  const files = ["api/system.py", "ops/loop.py", "ops/docker.py", "ops/store.py"];
  const codes = new Set<string>();
  for (const file of files) {
    const source = readFileSync(resolve(process.cwd(), "../backend/aegisflow", file), "utf8");
    for (const match of source.matchAll(
      /(?:ApiError\(\d+,\s*|Conflict\(|ManagerError\(|code=|payload\.get\("code",\s*|row\["code"\] or\s*)"([a-z_]+)"/g,
    )) {
      codes.add(match[1]);
    }
  }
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
