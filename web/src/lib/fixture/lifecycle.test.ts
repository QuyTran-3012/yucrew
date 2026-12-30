import { expect, it } from "vitest";
import { pendingGates, type StudioSnapshot } from "../studio-client";
import { reduce, type Action } from "./reducer";
import { seed } from "./dataset";
import { approve, requestChanges } from "./test-helpers";
import { validateSnapshot, validationErrors } from "./validation";
import { registry, isRequestable } from "../registry";
import { emptySnapshot } from "./state";
let counter = 0;
const meta = () => ({ id: `lifecycle-${++counter}`, at: "2026-12-23T08:00:00Z", actor: "owner" });
function identity(value: unknown): string {
  if (!value || typeof value !== "object") throw new Error("invalid_versioned_object");
  for (const key of ["gateRunId", "role"]) if (key in value) return String(Reflect.get(value, key));
  if ("data" in value && value.data && typeof value.data === "object") {
    for (const key of ["id", "attempt_id", "stage_run_id", "task_id", "request_id"])
      if (key in value.data) return String(Reflect.get(value.data, key));
  }
  throw new Error("missing_object_identity");
}
function unchangedRevision(before: StudioSnapshot, after: StudioSnapshot) {
  for (const field of [
    "requests",
    "tasks",
    "stageRuns",
    "attempts",
    "artifacts",
    "gates",
    "fleet",
  ] as const) {
    const previous = new Map(before[field].map((o) => [identity(o), o]));
    for (const object of after[field]) {
      const old = previous.get(identity(object));
      if (old?.revision === object.revision) expect(object).toEqual(old);
      else if (old) expect(object.etag).not.toBe(old.etag);
    }
  }
  for (const artifact of before.artifacts)
    expect(after.artifacts.find((a) => a.data.id === artifact.data.id)).toEqual(artifact);
}
function act(s: StudioSnapshot, a: Action) {
  const result = reduce(s, a);
  expect(result.result.kind, JSON.stringify(result.result)).toBe("recorded");
  unchangedRevision(s, result.next);
  expect(validateSnapshot(result.next), validationErrors()).toBe(true);
  return result.next;
}
it("closes cancelled gates, preserves paused ones and refuses old decisions", () => {
  const r = seed.requests.find((r) => r.data.key === "REQ-071")!;
  const input = {
    projectId: seed.projectId,
    requestId: r.data.request_id,
    revision: r.revision,
    etag: r.etag,
    idempotencyKey: "cancel",
  };
  const paused = act(seed, { ...meta(), operation: "control", input: { ...input, action: "pause" } });
  expect(pendingGates(paused).some((g) => g.gateRunId === "AP-PLAN-1")).toBe(true);
  expect(reduce(paused, approve("AP-PLAN-1")).result).toEqual({
    kind: "blocked",
    reasons: ["not_applicable"],
  });
  const cancelled = act(seed, { ...meta(), operation: "control", input: { ...input, action: "cancel" } });
  expect(pendingGates(cancelled).some((g) => g.gateRunId === "AP-PLAN-1")).toBe(false);
  expect(cancelled.gates.find((g) => g.gateRunId === "AP-PLAN-1")?.closedReason).toBe("request_cancelled");
  expect(reduce(cancelled, approve("AP-PLAN-1")).result.kind).toBe("stale");
});
it("keeps evidence immutable and bumps changed objects for PR rejection", () => {
  const next = act(seed, requestChanges("AP-PR-1"));
  expect(next.requests.find((r) => r.data.key === "REQ-075")?.headSha).not.toBe(
    seed.requests.find((r) => r.data.key === "REQ-075")?.headSha,
  );
});
it("plans several tasks with dependencies and unique project keys", () => {
  const r = seed.requests.find((r) => r.data.key === "REQ-071")!;
  expect(r.plans.at(-1)?.data.tasks).toHaveLength(3);
  expect(r.plans.at(-1)?.data.tasks.some((t) => t.depends_on.length > 0)).toBe(true);
  expect(new Set(seed.tasks.map((t) => t.data.key)).size).toBe(seed.tasks.length);
});
it("refuses to create a request with the generated workflow", () => {
  const s = emptySnapshot("generated");
  const { next, result } = reduce(s, {
    ...meta(),
    operation: "create",
    input: {
      projectId: s.projectId,
      idempotencyKey: "generated",
      title: "Scaffold",
      workflow: "scaffold",
      touchesUi: false,
    },
  });
  expect(result).toEqual({ kind: "blocked", reasons: ["workflow_not_allowed"] });
  expect(next.requests).toEqual([]);
});
for (const workflow of Object.keys(registry.workflows).filter(isRequestable)) {
  for (const ui of [false, true]) {
    if (workflow === "ui-feature" && !ui) continue;
    it(`runs ${workflow} UI=${ui} through changes at every gate to merge`, () => {
      let s = emptySnapshot("full-run");
      const ctx = meta();
      s = act(s, {
        ...ctx,
        operation: "create",
        input: {
          projectId: s.projectId,
          idempotencyKey: ctx.id,
          title: "Search saved notes",
          workflow,
          touchesUi: ui,
        },
      });
      const id = s.requests[0].data.request_id;
      const changed = new Set<string>();
      for (let n = 0; n < 100 && s.requests[0].currentStageId; n++) {
        const gate = pendingGates(s)[0];
        if (gate) {
          const ctx = meta();
          const reject = !changed.has(gate.gate);
          changed.add(gate.gate);
          s = act(
            s,
            reject
              ? requestChanges(gate.gateRunId, { idempotencyKey: ctx.id }, s)
              : approve(gate.gateRunId, { idempotencyKey: ctx.id }, s),
          );
        } else {
          const r = s.requests[0];
          const ctx = meta();
          s = act(s, {
            ...ctx,
            operation: "advance",
            input: {
              projectId: s.projectId,
              idempotencyKey: ctx.id,
              requestId: id,
              revision: r.revision,
              etag: r.etag,
            },
          });
        }
      }
      expect(s.requests[0].data.status).toBe("merged");
      expect(s.requests[0].merge?.receipt).not.toBeNull();
      expect(s.requests[0].currentStageId).toBeNull();
    });
  }
}
it("cancels dropped tasks and retains the earlier plan and task history", () => {
  const next = act(
    seed,
    requestChanges("AP-PLAN-1", { comment: "Keep the core scope and defer the extra regression task" }),
  );
  const r = next.requests.find((r) => r.data.key === "REQ-071")!;
  expect(r.plans.at(-1)?.data.tasks).toHaveLength(2);
  const dropped = seed.requests.find((r) => r.data.key === "REQ-071")!.plans.at(-1)!.data.tasks[2];
  expect(next.tasks.find((t) => t.data.key === dropped.key)?.data.status).toBe("cancelled");
  expect(r.steps.some((s) => s.taskKey === dropped.key)).toBe(false);
});
it("retains drafts without gates and submits them once", () => {
  const ctx = meta();
  let s = act(seed, {
    ...ctx,
    operation: "create",
    input: {
      projectId: seed.projectId,
      idempotencyKey: ctx.id,
      title: "Draft: group notes by notebook",
      workflow: "feature",
      touchesUi: false,
      draft: true,
    },
  });
  const r = s.requests.at(-1)!;
  expect(pendingGates(s).some((g) => g.requestId === r.data.request_id)).toBe(false);
  const submit = {
    ...meta(),
    operation: "control" as const,
    input: {
      projectId: s.projectId,
      idempotencyKey: "submit",
      requestId: r.data.request_id,
      revision: r.revision,
      etag: r.etag,
      action: "resume" as const,
    },
  };
  s = act(s, submit);
  expect(pendingGates(s).filter((g) => g.requestId === r.data.request_id)).toHaveLength(1);
  expect(reduce(s, submit).next).toEqual(s);
});
it("runs every approved task in dependency order with separate task and request verification", () => {
  let s = act(seed, approve("AP-PLAN-1"));
  const id = s.requests.find((r) => r.data.key === "REQ-071")!.data.request_id;
  for (let n = 0; n < 60 && s.requests.find((r) => r.data.request_id === id)!.currentStageId; n++) {
    const gate = pendingGates(s).find((g) => g.requestId === id);
    const ctx = meta();
    if (gate) s = act(s, approve(gate.gateRunId, { idempotencyKey: ctx.id }, s));
    else {
      const r = s.requests.find((r) => r.data.request_id === id)!;
      s = act(s, {
        ...ctx,
        operation: "advance",
        input: {
          projectId: s.projectId,
          requestId: id,
          revision: r.revision,
          etag: r.etag,
          idempotencyKey: ctx.id,
        },
      });
    }
  }
  const r = s.requests.find((r) => r.data.request_id === id)!;
  expect(r.data.status).toBe("merged");
  const runs = s.stageRuns.filter((r) => r.data.request_id === id);
  const taskRuns = runs.filter((r) => r.data.stage_id === "implement");
  expect(taskRuns.map((run) => s.tasks.find((t) => t.data.task_id === run.data.task_id)!.data.key)).toEqual(
    r.plans.at(-1)!.data.tasks.map((t) => t.key),
  );
  expect(runs.filter((r) => r.data.stage_id === "verify" && r.data.scope === "task")).toHaveLength(3);
  expect(runs.filter((r) => r.data.stage_id === "verify" && r.data.scope === "request")).toHaveLength(1);
});
it("does not let a retry spend an unsettled reservation or exceed its retry kind", () => {
  const base = structuredClone(seed);
  const task = base.tasks[0];
  task.data.status = "failed";
  task.pendingTokens = 100;
  const action = {
    ...meta(),
    operation: "retry" as const,
    input: {
      projectId: base.projectId,
      taskId: task.data.task_id,
      revision: task.revision,
      etag: task.etag,
      idempotencyKey: "retry",
    },
  };
  expect(reduce(base, action).result).toEqual({ kind: "blocked", reasons: ["reconciliation_required"] });
  task.pendingTokens = null;
  task.retryCounts.temporary = 1;
  task.retryCount = 1;
  expect(reduce(base, action).result).toEqual({ kind: "blocked", reasons: ["retry_limit"] });
});
it("keeps ETags valid quoted HTTP validators after revisions change", () => {
  const next = reduce(seed, approve("AP-PLAN-1")).next;
  for (const collection of [next.requests, next.tasks, next.stageRuns, next.attempts, next.gates]) {
    for (const object of collection) expect(object.etag).toMatch(/^"[^\"]+"$/);
  }
});
it("returns the revision actually recorded by a control command", () => {
  const r = seed.requests.find((r) => r.data.key === "REQ-071")!;
  const result = reduce(seed, {
    ...meta(),
    operation: "control",
    input: {
      projectId: seed.projectId,
      requestId: r.data.request_id,
      idempotencyKey: "pause-revision",
      revision: r.revision,
      etag: r.etag,
      action: "pause",
    },
  });
  expect(result.result.kind).toBe("recorded");
  if (result.result.kind === "recorded")
    expect(result.result.value.revision).toBe(
      result.next.requests.find((row) => row.data.request_id === r.data.request_id)!.revision,
    );
});
it("does not count a cancelled running attempt as passed in the fleet", () => {
  const r = seed.requests.find((r) => r.data.key === "REQ-079")!;
  const next = reduce(seed, {
    ...meta(),
    operation: "control",
    input: {
      projectId: seed.projectId,
      requestId: r.data.request_id,
      idempotencyKey: "cancel-fleet",
      revision: r.revision,
      etag: r.etag,
      action: "cancel",
    },
  }).next;
  expect(next.fleet.reduce((sum, row) => sum + row.passed, 0)).toBe(
    seed.fleet.reduce((sum, row) => sum + row.passed, 0),
  );
});

it.each(["status", "failed task", "unfinished run", "open gate", "reconciliation", "pending tokens"])(
  "refuses request retry for %s",
  (condition) => {
    const s = structuredClone(seed);
    const r = s.requests[0];
    r.data.status = "failed";
    r.blockedReason = null;
    s.tasks = s.tasks.filter((t) => t.data.request_id !== r.data.request_id);
    s.stageRuns = s.stageRuns.filter((run) => run.data.request_id !== r.data.request_id);
    s.gates = s.gates.filter((g) => g.requestId !== r.data.request_id);
    if (condition === "status") r.data.status = "running";
    if (condition === "failed task") {
      const task = structuredClone(seed.tasks[0]);
      task.data.request_id = r.data.request_id;
      task.data.status = "failed";
      s.tasks.push(task);
    }
    if (condition === "unfinished run") {
      const run = structuredClone(seed.stageRuns[0]);
      run.data.request_id = r.data.request_id;
      run.data.status = "running";
      s.stageRuns.push(run);
    }
    if (condition === "open gate") {
      const gate = structuredClone(seed.gates.find((g) => g.state === "pending")!);
      gate.requestId = r.data.request_id;
      s.gates.push(gate);
    }
    if (condition === "reconciliation") r.blockedReason = "reconciliation_required";
    if (condition === "pending tokens") {
      const run = structuredClone(seed.stageRuns[0]);
      run.data.request_id = r.data.request_id;
      run.data.status = "failed";
      s.stageRuns.push(run);
      const attempt = structuredClone(seed.attempts[0]);
      attempt.data.stage_run_id = run.data.stage_run_id;
      attempt.pendingTokens = 1;
      s.attempts.push(attempt);
    }
    const input = {
      projectId: s.projectId,
      requestId: r.data.request_id,
      revision: r.revision,
      etag: r.etag,
      idempotencyKey: "request-retry",
      action: "retry",
    } as const;
    expect(reduce(s, { ...meta(), operation: "control", input } as Action).result).toEqual({
      kind: "blocked",
      reasons: [
        condition === "reconciliation" || condition === "pending tokens"
          ? "reconciliation_required"
          : "not_applicable",
      ],
    });
  },
);

it("retries request in the correct workflow group and clears blockers", () => {
  for (const planning of [true, false]) {
    const s = structuredClone(seed);
    const r = s.requests[0];
    r.data.status = "blocked";
    r.blockedReason = "base_changed";
    r.previousStatus = "running";
    s.tasks = s.tasks.filter((t) => t.data.request_id !== r.data.request_id);
    s.stageRuns = s.stageRuns.filter((run) => run.data.request_id !== r.data.request_id);
    s.gates = s.gates.filter((g) => g.requestId !== r.data.request_id);
    r.cursor = planning
      ? r.steps.findIndex((step) => registry.workflows[r.workflow].planning.includes(step.stageId))
      : r.steps.length;
    expect(r.cursor).toBeGreaterThanOrEqual(0);
    const input = {
      projectId: s.projectId,
      requestId: r.data.request_id,
      revision: r.revision,
      etag: r.etag,
      idempotencyKey: "retry",
      action: "retry",
    } as const;
    const outcome = reduce(s, { ...meta(), operation: "control", input } as Action);
    expect(outcome.result.kind).toBe("recorded");
    const result = outcome.next.requests[0];
    expect(result.data.status).toBe(planning ? "planning" : "running");
    expect(result.blockedReason).toBeNull();
    expect(result.previousStatus).toBeNull();
  }
});

it("resumes a paused blocked request to blocked", () => {
  const s = structuredClone(seed);
  const r = s.requests[0];
  r.data.status = "paused";
  r.previousStatus = "running";
  r.blockedReason = "base_changed";
  const input = {
    projectId: s.projectId,
    requestId: r.data.request_id,
    revision: r.revision,
    etag: r.etag,
    idempotencyKey: "resume-blocked",
    action: "resume",
  } as const;
  const resumed = reduce(s, { ...meta(), operation: "control", input }).next.requests[0];
  expect(resumed.data.status).toBe("blocked");
  expect(resumed.previousStatus).toBe("running");
});

it("pausing a blocked request preserves its original previous status", () => {
  const s = structuredClone(seed);
  const r = s.requests[0];
  r.data.status = "blocked";
  r.previousStatus = "running";
  r.blockedReason = "base_changed";
  const input = {
    projectId: s.projectId,
    requestId: r.data.request_id,
    revision: r.revision,
    etag: r.etag,
    idempotencyKey: "pause-blocked",
    action: "pause",
  } as const;
  expect(reduce(s, { ...meta(), operation: "control", input }).next.requests[0].previousStatus).toBe(
    "running",
  );
});
