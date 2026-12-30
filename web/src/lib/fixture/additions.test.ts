import { expect, it } from "vitest";
import { seed, projects, DATASET_VERSION } from "./dataset";
import { reduce } from "./reducer";
import { approve } from "./test-helpers";
import { diffForTask } from "./content/project";
import { outputContent } from "./content/outputs";
import { registry, stageWithOutput } from "../registry";
it("keeps the original gate target separate from the mutable gate revision", () => {
  const r = seed.requests.find((r) => r.data.key === "REQ-071")!;
  const gates = seed.gates.filter((g) => g.requestId === r.data.request_id && g.gate === "plan");
  expect(gates.map((g) => g.targetRevision)).toEqual([1, 2]);
  const decided = reduce(seed, approve("AP-PLAN-1")).next.gates.find((g) => g.gateRunId === "AP-PLAN-1")!;
  expect(decided.targetRevision).toBe(2);
  expect(decided.revision).toBeGreaterThan(2);
  expect(decided.approval?.revision).toBe(decided.targetRevision);
  expect(DATASET_VERSION).toBeGreaterThan(2);
});
it("classifies title layout as UI with a frozen baseline and still starts implementation", () => {
  const r = seed.requests.find((r) => r.data.key === "REQ-071")!;
  expect(r.flags).toEqual({ touches_ui: true, touches_backend: false, has_approved_baseline: true });
  expect(r.plans.at(-1)?.data.baseline_digest).toBeTruthy();
  expect(r.plans.at(-1)?.data.tasks.every((t) => t.touches_ui && !t.touches_backend && t.ui !== null)).toBe(
    true,
  );
  const design = registry.workflows[r.workflow].design.stages;
  expect(
    r.steps
      .filter((s) => design.includes(s.stageId))
      .every((s) => s.skipped && s.reason === "approved_baseline"),
  ).toBe(true);
  expect(r.steps.find((s) => s.stageId === stageWithOutput("browser_qa"))?.skipped).toBe(false);
  expect(
    reduce(seed, approve("AP-PLAN-1")).next.requests.find((v) => v.data.key === "REQ-071")?.currentStageId,
  ).toBe(registry.workflows[r.workflow].per_task[0]);
});
it("keeps every diff inside the plan and exactly matches each task handoff", () => {
  for (const s of projects)
    for (const r of s.requests) {
      const tasks = r.plans.at(-1)!.data.tasks;
      const diff = diffForTask(r);
      expect(diff.files.length).toBeGreaterThanOrEqual(3);
      expect(diff.files.length).toBeLessThanOrEqual(4);
      expect(diff.text).not.toContain("Existing note behavior");
      expect((diff.text.match(/^@@ /gm) ?? []).length).toBeGreaterThanOrEqual(4);
      expect(diff.files.some((p) => p.includes("test"))).toBe(true);
      expect(diff.files.every((p) => tasks.some((t) => t.allowed_files.includes(p)))).toBe(true);
      const changed: string[] = [];
      for (const task of tasks) {
        const own = diffForTask(r, task.key);
        const handoff = outputContent("handoff", s, r, "task", task.key);
        expect(handoff.kind).toBe("handoff");
        if (handoff.kind === "handoff")
          expect(handoff.value.changed_files.toSorted()).toEqual(own.files.toSorted());
        expect(own.files.every((p) => task.allowed_files.includes(p))).toBe(true);
        changed.push(...own.files);
      }
      expect([...new Set(changed)].toSorted()).toEqual(diff.files.toSorted());
    }
});
it("stores trimmed descriptions and maps absent or blank ones to null", () => {
  for (const [index, description] of ["  Preserve selection while filtering.  ", "  ", undefined].entries()) {
    const result = reduce(seed, {
      operation: "create",
      id: `description-${index}`,
      actor: "owner",
      at: "2026-12-23T12:00:00Z",
      input: {
        projectId: seed.projectId,
        idempotencyKey: `description-${index}`,
        title: "Filter notes",
        workflow: "small-change",
        touchesUi: false,
        description,
      },
    });
    expect(result.result.kind).toBe("recorded");
    expect(result.next.requests.at(-1)?.description).toBe(description?.trim() || null);
  }
  expect(
    projects.every((s) => s.requests.every((r) => r.description && r.description.trim() === r.description)),
  ).toBe(true);
});
it("binds a newly opened gate to the committed target revision", () => {
  for (const gate of seed.gates.filter((g) => g.state === "pending")) {
    const r = seed.requests.find((r) => r.data.request_id === gate.requestId)!;
    const expected =
      gate.gate === "plan"
        ? r.plans.at(-1)!.revision
        : gate.gate === "design"
          ? r.designs.at(-1)!.revision
          : r.revision;
    expect(gate.targetRevision).toBe(expected);
  }
});
it("aggregates every task handoff in the PR diff for REQ-071", () => {
  let s = reduce(seed, approve("AP-PLAN-1")).next;
  const id = s.requests.find((r) => r.data.key === "REQ-071")!.data.request_id;
  for (let n = 0; n < 40; n++) {
    if (s.gates.some((g) => g.requestId === id && g.gate === "pr" && g.state === "pending")) break;
    const r = s.requests.find((r) => r.data.request_id === id)!;
    s = reduce(s, {
      operation: "advance",
      id: `pr-diff-${n}`,
      actor: "owner",
      at: "2026-12-23T12:00:00Z",
      input: {
        projectId: s.projectId,
        requestId: id,
        idempotencyKey: `pr-diff-${n}`,
        revision: r.revision,
        etag: r.etag,
      },
    }).next;
  }
  const r = s.requests.find((r) => r.data.request_id === id)!;
  const diff = s.diffs.findLast((d) => d.requestId === id && d.headSha === r.headSha)!;
  const handoffFiles = s.artifacts.flatMap((a) =>
    a.data.request_id === id && a.data.head_sha === r.headSha && a.content.kind === "handoff"
      ? a.content.value.changed_files
      : [],
  );
  expect(diff.files.length).toBe(4);
  expect(diff.files.toSorted()).toEqual([...new Set(handoffFiles)].toSorted());
  expect(s.artifacts.some((a) => a.data.request_id === id && a.content.kind === "browser_qa")).toBe(true);
});
