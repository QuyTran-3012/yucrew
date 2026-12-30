import { render, screen, within } from "@testing-library/react";
import { expect, it } from "vitest";
import { StudioProvider } from "@/lib/studio-provider";
import { createHarness } from "@/lib/fixture/test-harness";
import { RevisionChanges } from "./revision-changes";
import type { ReviewData } from "./evidence";
async function views(id: string) {
  const h = createHarness();
  const snapshot = await h.client.snapshot(h.projectId);
  const gate = snapshot.gates.find((g) => g.gateRunId === id)!;
  const request = snapshot.requests.find((r) => r.data.request_id === gate.requestId)!;
  const before: ReviewData = { snapshot, gate, request };
  return { h, before, after: structuredClone(before) };
}
it("names changed fields per task and focuses the comparison", async () => {
  const { h, before, after } = await views("AP-PLAN-1");
  const plan = after.request.plans.find((p) => p.data.digest === after.gate.digest)!;
  plan.data.tasks[0].goal = "Revised goal";
  plan.data.tasks[0].allowed_files.push("src/new-file.ts");
  plan.data.tasks[0].tests.push("npm run lint");
  plan.data.tasks[0].criteria.push("AC-NEW");
  render(
    <StudioProvider client={h.client}>
      <RevisionChanges before={before} after={after} />
    </StudioProvider>,
  );
  for (const field of ["Goal", "Allowed files", "Tests", "Acceptance criteria"])
    expect(screen.getByText(`TASK-412 · ${field}`)).toBeVisible();
  expect(screen.getByRole("region", { name: "What changed" })).toHaveFocus();
});
it("compares design tokens, components and images by name", async () => {
  const { h, before, after } = await views("AP-DESIGN-1");
  for (const a of after.snapshot.artifacts.filter(
    (a) => a.data.request_id === after.request.data.request_id,
  )) {
    if (a.content.kind === "tokens") a.content.value.used["space.menu"] = "var(--spacing-8)";
    if (a.content.kind === "prototype") a.content.value.components.reused.push("NewButton");
    if (a.content.kind === "design_check") a.content.value.screenshots[0].sha256 = "b".repeat(64);
  }
  render(
    <StudioProvider client={h.client}>
      <RevisionChanges before={before} after={after} />
    </StudioProvider>,
  );
  expect(screen.getByText("Tokens · space.menu")).toBeVisible();
  expect(screen.getByText("Components")).toBeVisible();
  expect(screen.getByText(/^Images ·/)).toBeVisible();
});
it("compares PR heads, files and merge checks", async () => {
  const { h, before, after } = await views("AP-PR-1");
  const pr = after.snapshot.artifacts.findLast(
    (a) => a.data.request_id === after.request.data.request_id && a.content.kind === "pr",
  )!;
  if (pr.content.kind === "pr") pr.content.value.head_sha = "c".repeat(40);
  after.snapshot.diffs
    .findLast((d) => d.requestId === after.request.data.request_id)!
    .files.push("src/new-file.ts");
  after.snapshot.prChecks
    .filter((c) => c.requestId === after.request.data.request_id)
    .forEach((c) => {
      c.passed = false;
    });
  render(
    <StudioProvider client={h.client}>
      <RevisionChanges before={before} after={after} />
    </StudioProvider>,
  );
  expect(within(screen.getByRole("region", { name: "What changed" })).getByText("Head SHA")).toBeVisible();
  expect(screen.getByText("Files · src/new-file.ts")).toBeVisible();
  expect(screen.getByText("Checks · Protected target branch")).toBeVisible();
});
