import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";
import { expect, test } from "vitest";
import { projects } from "./dataset";

test("exports the shared studio seed", () => {
  const path = resolve(process.cwd(), "../backend/tests/fixtures/studio-seed.json");
  const snapshots = projects.map(({ receipts, ...snapshot }) => {
    void receipts;
    return snapshot;
  });
  const json = `${JSON.stringify(snapshots, null, 2)}\n`;
  if (process.env.UPDATE_SEED === "1") writeFileSync(path, json);
  expect(
    existsSync(path) ? readFileSync(path, "utf8") : null,
    "Run UPDATE_SEED=1 npm test -- src/lib/fixture/seed-export.test.ts",
  ).toBe(json);
});
