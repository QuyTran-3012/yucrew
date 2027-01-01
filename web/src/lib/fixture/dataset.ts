import { requestDetails } from "./content/request-details";
import { syncTaskBudgets } from "./tasks";
import { FIXTURE_NOW, requestTitles, planFeedback, projectNames } from "./content/project";
import { updateFleet } from "./fleet";
import { pendingGates } from "../studio-client";
import type { GateKind } from "@/generated/contracts";
import type { RequestView } from "../studio-client";
import { registry, resolveStages, stageWithOutput } from "../registry";
import { createSimulatedRequest, submitDraft } from "./creation";
import { reduce } from "./reducer";
import { emptySnapshot, etag, sha, type FixtureSnapshot } from "./state";
export const DATASET_VERSION = 4;
export { FIXTURE_NOW };
export const PROJECT_IDS = ["fixture-workspace", "fixture-sandbox", "fixture-reading"] as const;
const baseTime = Date.parse(FIXTURE_NOW) - 45 * 60 * 60 * 1000;
function build(projectId: string): FixtureSnapshot {
  const s = emptySnapshot(projectId);
  if (projectId === "fixture-reading") {
    s.projectName = projectNames[projectId];
    return s;
  }
  let sequence = 0;
  function context() {
    sequence++;
    return {
      at: new Date(baseTime + sequence * 45 * 60 * 1000).toISOString(),
      actor: "owner",
      id: `${projectId}-${sequence}`,
    };
  }
  function add(number: number, workflow: RequestView["workflow"], touchesUi = false) {
    return createSimulatedRequest(
      s,
      {
        title: requestTitles[number] ?? "Improve the notes workspace",
        workflow,
        ...requestDetails[number],
        touchesUi: requestDetails[number]?.touchesUi ?? touchesUi,
      },
      context(),
      undefined,
      number,
    );
  }
  function request(id: string) {
    const r = s.requests.find((r) => r.data.request_id === id);
    if (!r) throw new Error("missing_seed_request");
    return r;
  }
  function decide(r: RequestView, decision: "approve" | "request_changes" = "approve") {
    const gate = pendingGates(s).find((g) => g.requestId === r.data.request_id);
    if (!gate) throw new Error("missing_seed_gate");
    const ctx = context();
    const result = reduce(s, {
      ...ctx,
      operation: "decide",
      input: {
        projectId,
        idempotencyKey: ctx.id,
        requestId: r.data.request_id,
        gateRunId: gate.gateRunId,
        gate: gate.gate,
        revision: gate.revision,
        etag: gate.etag,
        digest: gate.digest,
        decision,
        comment: decision === "request_changes" ? planFeedback : undefined,
      },
    });
    if (result.result.kind !== "recorded") throw new Error(`seed_decision_${result.result.kind}`);
    Object.assign(s, result.next);
  }
  function drive(id: string, stop: (r: RequestView) => boolean) {
    for (let count = 0; count < 50; count++) {
      const r = request(id);
      if (stop(r)) return;
      if (pendingGates(s).some((g) => g.requestId === id)) decide(r);
      else {
        const ctx = context();
        const result = reduce(s, {
          ...ctx,
          operation: "advance",
          input: { projectId, idempotencyKey: ctx.id, requestId: id, revision: r.revision, etag: r.etag },
        });
        if (result.result.kind !== "recorded") throw new Error(`seed_advance_${result.result.kind}`);
        Object.assign(s, result.next);
      }
    }
    throw new Error("seed_iteration_limit");
  }
  function alias(id: string, gateKind: GateKind, name: string) {
    const gate = pendingGates(s).find((g) => g.requestId === id && g.gate === gateKind);
    if (!gate) throw new Error("missing_seed_alias");
    const run = s.stageRuns.find((r) => r.data.stage_run_id === gate.gateRunId);
    if (run) {
      run.data.stage_run_id = name;
      run.etag = etag(name, run.revision);
    }
    gate.gateRunId = name;
    gate.etag = etag(name, gate.revision);
  }
  if (projectId === PROJECT_IDS[1]) {
    const design = createSimulatedRequest(
      s,
      {
        title: "Design order management",
        description: "Design an order management service with a review before planning.",
        workflow: "feature",
        touchesUi: false,
        designChoice: "always",
        draft: true,
      },
      context(),
      undefined,
      1,
    );
    design.flags.design = "full";
    design.flags.design_large = true;
    design.steps = resolveStages(design.workflow, design.flags, []);
    submitDraft(s, design, context());
    syncTaskBudgets(s);
    updateFleet(s);
    return s;
  }
  const first = add(71, "small-change");
  decide(first, "request_changes");
  alias(first.data.request_id, "plan", "AP-PLAN-1");
  const verifying = add(72, "feature");
  drive(
    verifying.data.request_id,
    (r) => r.steps[r.cursor]?.scope === "request" && r.currentStageId === stageWithOutput("verify"),
  );
  const security = add(73, "feature");
  drive(security.data.request_id, (r) =>
    pendingGates(s).some((g) => g.requestId === r.data.request_id && g.gate === "pr"),
  );
  const securityGate = pendingGates(s).find((g) => g.requestId === security.data.request_id);
  if (securityGate) securityGate.blockers.push("blocking_findings");
  const design = add(74, "ui-feature", true);
  drive(design.data.request_id, (r) =>
    pendingGates(s).some((g) => g.requestId === r.data.request_id && g.gate === "design"),
  );
  decide(request(design.data.request_id), "request_changes");
  drive(design.data.request_id, (r) =>
    pendingGates(s).some((g) => g.requestId === r.data.request_id && g.gate === "design"),
  );
  alias(design.data.request_id, "design", "AP-DESIGN-1");
  const pr = add(75, "small-change");
  drive(pr.data.request_id, (r) =>
    pendingGates(s).some((g) => g.requestId === r.data.request_id && g.gate === "pr"),
  );
  alias(pr.data.request_id, "pr", "AP-PR-1");
  const carried = add(76, "feature");
  decide(carried);
  const carriedRequest = request(carried.data.request_id);
  const original = s.gates.find((g) => g.requestId === carried.data.request_id && g.decision === "approve");
  if (!original?.decisionId) throw new Error("missing_carryover_approval");
  carriedRequest.baseSha = sha(2);
  carriedRequest.carryovers.push({
    revision: 1,
    etag: etag("carryover", 1),
    data: {
      approval_id: original.decisionId,
      gate: "plan",
      from_base_sha: sha(1),
      to_base_sha: sha(2),
      changed_paths: ["docs/guide.md"],
      overlap: [],
      patch_applies: true,
      refactor_ui: false,
      rule_version: "fixture-v1",
    },
  });
  const bug = add(77, "bugfix");
  decide(bug);
  add(78, "refactor", true);
  const unknown = add(79, "feature");
  decide(unknown);
  const attempt = s.attempts.findLast((a) =>
    s.stageRuns.some(
      (r) => r.data.stage_run_id === a.data.stage_run_id && r.data.request_id === unknown.data.request_id,
    ),
  );
  if (attempt) {
    attempt.accountLabel = "Work account";
    attempt.route = {
      reason: "earlier_unavailable",
      skipped: [{ cli: "claude", accountLabel: "Backup account", code: "quota" }],
    };
    attempt.usage = [
      {
        provider: "simulated",
        provider_call_id: `${attempt.data.attempt_id}-call`,
        source_namespace: "fixture",
        attempt_id: attempt.data.attempt_id,
        project_id: projectId,
        request_id: unknown.data.request_id,
        stage_run_id: attempt.data.stage_run_id,
        input_uncached: 120,
        input_total: null,
        cache_read: null,
        cache_write: null,
        output_total: 30,
        reasoning_output: null,
        cache_status: "missing",
        total_status: "partial",
      },
    ];
  }
  const failedRun = s.stageRuns.find(
    (run) =>
      run.data.request_id === verifying.data.request_id &&
      run.data.stage_id === stageWithOutput("verify") &&
      run.data.scope === "task",
  );
  const passed = s.attempts.find((a) => a.data.stage_run_id === failedRun?.data.stage_run_id);
  if (passed) {
    const failed = structuredClone(passed);
    failed.data.attempt_id += "-first";
    failed.etag = etag(failed.data.attempt_id, 1);
    failed.startedAt = new Date(Date.parse(passed.startedAt) - 90000).toISOString();
    failed.endedAt = new Date(Date.parse(passed.startedAt) - 60000).toISOString();
    failed.data.error_kind = "test_fail";
    failed.data.generation = 1;
    failed.outputArtifactIds = [];
    failed.checkpoint = null;
    failed.commands = [
      {
        command: "npm test -- note-list",
        result: "Expected selected note to remain visible; received clipped row (Simulated)",
        exitCode: 1,
        durationSeconds: 2.1,
      },
    ];
    passed.data.generation = 2;
    const task = s.tasks.find((t) => t.data.task_id === failedRun?.data.task_id);
    if (task) {
      task.retryCount = 1;
      task.retryCounts.fix = 1;
    }
    s.attempts.splice(s.attempts.indexOf(passed), 0, failed);
  }
  for (const [index, item] of [
    {
      requestId: security.data.request_id,
      code: "blocking_findings",
      cause: "An open high finding has no workspace scope check.",
      action: "Hold PR approval and ask the owner for a correction.",
    },
    {
      requestId: verifying.data.request_id,
      code: "verification_retry",
      cause: "The first verification found a clipped selected row.",
      action: "Verify the corrected checkpoint within the repair limit.",
    },
    {
      requestId: carried.data.request_id,
      code: "approval_carryover",
      cause: "Only documentation changed on the target branch.",
      action: "Keep plan approval and rerun final checks on the new base.",
    },
    {
      requestId: unknown.data.request_id,
      code: "usage_partial",
      cause: "The adapter did not report cache counters.",
      action: "Show partial usage; do not invent cache totals.",
    },
  ].entries())
    s.managerDecisions.push({
      revision: 1,
      etag: etag(`policy-${index}`, 1),
      at: context().at,
      ...item,
      source: "policy",
      remainingRetries:
        registry.workflows["feature"].max_extra_attempts_per_request -
        s.tasks
          .filter((t) => t.data.request_id === item.requestId)
          .reduce((sum, task) => sum + task.retryCount, 0),
    });
  if (attempt)
    s.managerDecisions.push({
      revision: 1,
      etag: etag("route-sample", 1),
      at: context().at,
      requestId: unknown.data.request_id,
      code: "route_chosen",
      cause: "route",
      action: "choose",
      source: "policy",
      remainingRetries: 1,
    });
  syncTaskBudgets(s);
  updateFleet(s);
  // The ledger remains private to storage; seeded history is never a user replay key.
  s.receipts = [];
  return s;
}
function freeze<T>(value: T): T {
  if (value && typeof value === "object") {
    Object.values(value).forEach(freeze);
    Object.freeze(value);
  }
  return value;
}
export const projects = freeze(PROJECT_IDS.map(build));
export const seed = projects[0];
