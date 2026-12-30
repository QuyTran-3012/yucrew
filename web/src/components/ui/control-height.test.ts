import { readdirSync, readFileSync } from "node:fs";
import { join, relative } from "node:path";
import { expect, it } from "vitest";

it("keeps control heights and checkboxes in shared UI", () => {
  const root = join(process.cwd(), "src");
  const violations: string[] = [];
  function visit(dir: string) {
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const path = join(dir, entry.name);
      if (entry.isDirectory()) {
        if (relative(root, path) !== "components/ui") visit(path);
      } else if (
        /\.tsx?$/.test(entry.name) &&
        !entry.name.endsWith(".test.tsx") &&
        !entry.name.endsWith(".test.ts")
      ) {
        const text = readFileSync(path, "utf8");
        if (text.includes("h-(--control-height") || text.includes('type="checkbox"'))
          violations.push(relative(root, path));
      }
    }
  }
  visit(root);
  expect(violations).toEqual([]);
});
