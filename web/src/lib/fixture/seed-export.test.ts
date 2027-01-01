import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";
import { expect, test } from "vitest";
import { projects } from "./dataset";

test("exports the shared studio seed", () => {
  const path = resolve(process.cwd(), "../backend/tests/fixtures/studio-seed.json");
  const snapshots = projects.map(({ receipts, ...snapshot }) => {
    void receipts;
    // The server always sends these two on a gate; the demo data leaves them out unless they matter.
    // Seeded requests carry no Library, so the server lists every stack of their design as outside it.
    const gates = snapshot.gates.map((gate) => {
      const design = snapshot.artifacts.findLast(
        (item) => item.data.request_id === gate.requestId && item.content.kind === "system_design",
      );
      const stacks =
        gate.gate === "plan" && design?.content.kind === "system_design" ? design.content.value.stack : [];
      return { outsideStacks: stacks, canImportLibrary: false, ...gate };
    });
    const requests = snapshot.requests.map((request) => ({ canImportLibrary: false, ...request }));
    return { ...snapshot, gates, requests };
  });
  const json = `${JSON.stringify(snapshots, null, 2)}\n`;
  if (process.env.UPDATE_SEED === "1") writeFileSync(path, json);
  expect(
    existsSync(path) ? readFileSync(path, "utf8") : null,
    "Run UPDATE_SEED=1 npm test -- src/lib/fixture/seed-export.test.ts",
  ).toBe(json);
});
