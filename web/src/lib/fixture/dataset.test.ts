import { expect, it } from "vitest";
import receipts from "../../../../backend/tests/fixtures/req071/receipts.json";
import { seed, projects } from "./dataset";
import { validateSnapshot, validationErrors } from "./validation";
import { reduce } from "./reducer";
import { approve, requestChanges } from "./test-helpers";
it("validates seed schemas and links for both projects", () => {
  for (const project of projects) expect(validateSnapshot(project), validationErrors()).toBe(true);
  expect(seed.requests.find((r) => r.data.key === "REQ-071")?.plans).toHaveLength(2);
  expect(seed.requests.some((r) => r.carryovers.length > 0)).toBe(true);
  expect(seed.attempts.some((a) => a.usage === null)).toBe(true);
  expect(seed.attempts.some((a) => a.usage?.some((u) => u.cache_read === null))).toBe(true);
});
it("uses all unique REQ071 receipts when implement starts", () => {
  const s = reduce(seed, approve("AP-PLAN-1")).next;
  const request = s.requests.find((r) => r.data.key === "REQ-071")!;
  const attempt = s.attempts.findLast((a) =>
    s.stageRuns.some(
      (r) => r.data.stage_run_id === a.data.stage_run_id && r.data.request_id === request.data.request_id,
    ),
  )!;
  const unique = [
    ...new Map(
      receipts.map((r) => [JSON.stringify([r.provider, r.source_namespace, r.provider_call_id]), r]),
    ).values(),
  ];
  for (const field of [
    "input_uncached",
    "cache_read",
    "cache_write",
    "output_total",
    "reasoning_output",
  ] as const) {
    expect(attempt.usage?.reduce((sum, u) => sum + (u[field] ?? 0), 0)).toBe(
      unique.reduce((sum, u) => sum + u[field], 0),
    );
  }
});
it("rejects broken links in both directions and mismatched pending status", () => {
  const orphan = structuredClone(seed);
  orphan.attempts[0].outputArtifactIds = [];
  expect(validateSnapshot(orphan)).toBe(false);
  const missingProducer = structuredClone(seed);
  missingProducer.artifacts[0].data.attempt_id = "missing";
  expect(validateSnapshot(missingProducer)).toBe(false);
  const cancelled = structuredClone(seed);
  cancelled.requests.find((r) => r.data.key === "REQ-071")!.data.status = "cancelled";
  expect(validateSnapshot(cancelled)).toBe(false);
  const duplicateKey = structuredClone(seed);
  duplicateKey.tasks[1].data.key = duplicateKey.tasks[0].data.key;
  expect(validateSnapshot(duplicateKey)).toBe(false);
});
it("validates final merged snapshots for all workflows, UI flags and approved baselines", async () => {
  const { registry, isRequestable } = await import("../registry");
  const { emptySnapshot } = await import("./state");
  const { pendingGates } = await import("../studio-client");
  let sequence = 0;
  for (const workflow of Object.keys(registry.workflows).filter(isRequestable)) {
    for (const touchesUi of [false, true]) {
      if (workflow === "ui-feature" && !touchesUi) continue;
      for (const baseline of [false, true]) {
        const meta = () => ({ id: `dataset-run-${++sequence}`, at: "2026-12-23T10:00:00Z", actor: "owner" });
        const ctx = meta();
        let s = emptySnapshot("merged-project");
        s = reduce(s, {
          ...ctx,
          operation: "create",
          input: {
            projectId: s.projectId,
            idempotencyKey: ctx.id,
            title: "Keep note selection when filtering",
            workflow,
            touchesUi,
            hasApprovedBaseline: baseline,
          },
        }).next;
        const changed = new Set<string>();
        for (let n = 0; n < 80 && s.requests[0].currentStageId; n++) {
          const gate = pendingGates(s)[0];
          const ctx = meta();
          if (gate) {
            const reject = !changed.has(gate.gate);
            changed.add(gate.gate);
            s = reduce(
              s,
              (reject ? requestChanges : approve)(gate.gateRunId, { idempotencyKey: ctx.id }, s),
            ).next;
          } else {
            const r = s.requests[0];
            s = reduce(s, {
              ...ctx,
              operation: "advance",
              input: {
                projectId: s.projectId,
                idempotencyKey: ctx.id,
                requestId: r.data.request_id,
                revision: r.revision,
                etag: r.etag,
              },
            }).next;
          }
        }
        expect(s.requests[0].data.status).toBe("merged");
        expect(validateSnapshot(s), validationErrors()).toBe(true);
      }
    }
  }
});
it("spreads believable content across two days and retains a long Vietnamese path", async () => {
  const { FIXTURE_NOW, longPath } = await import("./content/project");
  const times = seed.requests.flatMap((r) => [r.createdAt, r.updatedAt]);
  expect(new Set(times.map((at) => at.slice(0, 10))).size).toBeGreaterThanOrEqual(2);
  expect(
    times.every(
      (at) =>
        Date.parse(at) < Date.parse(FIXTURE_NOW) &&
        Date.parse(at) >= Date.parse(FIXTURE_NOW) - 48 * 60 * 60 * 1000,
    ),
  ).toBe(true);
  expect(longPath).toMatch(/[à-ỹ]/u);
  expect(longPath.length).toBeGreaterThan(90);
  expect(seed.projectName).toBe("Notes");
  expect(projects[1].projectName).toBe("Agent Kit");
});

it("accepts a refined plan in saved sample data", () => {
  const data = structuredClone(seed);
  const plan = data.requests.find((request) => request.plans.length)!.plans.at(-1)!;
  plan.refinement = {
    approvedVersion: plan.data.version,
    approvedDigest: plan.data.digest,
    approvedPlan: structuredClone(plan.data),
    pieces: [{ taskKey: "TASK-6", splitFrom: "TASK-3" }],
  };
  expect(validateSnapshot(data), validationErrors()).toBe(true);
});

it("offers a plan gate with a system design and its matching review", () => {
  const s = projects[1];
  const gate = s.gates.find((g) => g.gate === "plan" && g.state === "pending")!;
  const design = s.artifacts.find(
    (a) => a.data.request_id === gate.requestId && a.content.kind === "system_design",
  )!;
  const review = s.artifacts.find(
    (a) => a.data.request_id === gate.requestId && a.content.kind === "system_design_review",
  )!;
  expect(review.content.kind).toBe("system_design_review");
  if (review.content.kind === "system_design_review")
    expect(review.content.value.design_digest).toBe(design.data.sha256);
  const plan = s.requests.find((r) => r.data.request_id === gate.requestId)?.plans.at(-1)?.data;
  expect(plan?.design_digest).toBe(design.data.sha256);
  expect(plan?.tasks.some((task) => task.allowed_files.includes("docs/architecture/orders.md"))).toBe(true);
});

it.each(["design", "plan"] as const)("returns the sample plan to %s", (revise) => {
  const s = projects[1];
  const gate = s.gates.find((g) => g.gate === "plan" && g.state === "pending")!;
  const before = s.artifacts.filter(
    (a) => a.data.request_id === gate.requestId && a.content.kind === "system_design",
  ).length;
  const result = reduce(s, requestChanges(gate.gateRunId, { revise }, s));
  expect(result.result.kind).toBe("recorded");
  const after = result.next.artifacts.filter(
    (a) => a.data.request_id === gate.requestId && a.content.kind === "system_design",
  ).length;
  expect(after).toBe(before + (revise === "design" ? 1 : 0));
  expect(
    result.next.gates.some(
      (g) => g.requestId === gate.requestId && g.gate === "plan" && g.state === "pending",
    ),
  ).toBe(true);
  expect(validateSnapshot(result.next), validationErrors()).toBe(true);
});

it("provides a dropped skill in the sample design attempt", async () => {
  const { createHarness } = await import("./test-harness");
  const h = createHarness({ allProjects: true });
  const snapshot = await h.client.snapshot(h.foreignProjectId);
  const design = snapshot.artifacts.find((a) => a.content.kind === "system_design")!;
  const trace = await h.client.context(h.foreignProjectId, design.data.stage_run_id);
  expect(
    trace.attempts.some((a) => a.skipped.some((s) => s.kind === "skill" && s.reason === "over_limit")),
  ).toBe(true);
});
