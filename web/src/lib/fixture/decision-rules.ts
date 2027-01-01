import { mergeCheckCodes } from "./content/project";
import type { BlockedReason, DecisionInput, GateView, RequestView, StudioSnapshot } from "../studio-client";
import { latestArtifact } from "./artifacts";
import { finishStage, goTo, touch } from "./progression";
import { enterStage, type Context } from "./stage-entry";
import { registry, stageWithOutput } from "../registry";
import { sha } from "./state";
export function approvalBlockers(s: StudioSnapshot, r: RequestView, gate: GateView): BlockedReason[] {
  const reasons = [...gate.blockers];
  if (gate.gate === "design") {
    const check = latestArtifact(s, r, "design_check");
    if (check?.content.kind !== "design_check" || !check.content.value.passed)
      reasons.push("design_check_required");
  }
  if (gate.gate !== "pr") return [...new Set(reasons)];
  const evidence = latestArtifact(s, r, "evidence");
  const verify = latestArtifact(s, r, "verify");
  const security = latestArtifact(s, r, "security");
  const review = latestArtifact(s, r, "review");
  const qa = latestArtifact(s, r, "browser_qa");
  const pr = latestArtifact(s, r, "pr");
  if (evidence?.content.kind !== "evidence") reasons.push("evidence_missing");
  else {
    const e = evidence.content.value;
    if (
      e.head_sha !== r.headSha ||
      e.base_sha !== r.baseSha ||
      e.plan_digest !== r.plans.at(-1)?.data.digest ||
      e.verify_id !== verify?.data.id ||
      e.security_id !== security?.data.id ||
      e.review_id !== review?.data.id ||
      (r.flags.touches_ui && e.browser_qa_id !== qa?.data.id) ||
      e.criteria.length === 0 ||
      e.criteria.some((c) => c.result !== "pass" || c.artifact_ids.length === 0)
    )
      reasons.push("evidence_stale");
  }
  if (
    pr?.content.kind !== "pr" ||
    pr.content.value.head_sha !== r.headSha ||
    pr.content.value.base_sha !== r.baseSha ||
    pr.content.value.evidence_digest !== evidence?.data.sha256
  )
    reasons.push("evidence_stale");
  if (
    verify?.content.kind !== "verify" ||
    !verify.content.value.passed ||
    verify.content.value.scope !== "request" ||
    verify.content.value.head_sha !== r.headSha ||
    verify.content.value.suites.length === 0 ||
    verify.content.value.suites.some((suite) => suite.executed < 1 || suite.failed > 0) ||
    verify.content.value.commands.some((c) => c.exit_code !== 0)
  )
    reasons.push("verify_required");
  if (
    security?.content.kind !== "security" ||
    !security.content.value.passed ||
    security.content.value.findings.some(
      (f) => f.status === "open" && (f.severity === "high" || f.severity === "critical"),
    )
  )
    reasons.push("blocking_findings");
  if (
    review?.content.kind !== "review" ||
    review.content.value.verdict !== "approve" ||
    review.content.value.must_fix.length > 0
  )
    reasons.push("review_required");
  if (r.flags.touches_ui && (qa?.content.kind !== "browser_qa" || !qa.content.value.passed))
    reasons.push("browser_qa_required");
  if (
    mergeCheckCodes.some(
      (code) =>
        !s.prChecks.some(
          (c) => c.requestId === r.data.request_id && c.headSha === r.headSha && c.code === code && c.passed,
        ),
    )
  )
    reasons.push("merge_protection_required");
  return [...new Set(reasons)];
}
export function recordDecision(
  s: StudioSnapshot,
  r: RequestView,
  gate: GateView,
  input: DecisionInput,
  ctx: Context,
) {
  if (gate.decision || gate.closedAt) throw new Error("already_decided");
  const decisionId = `${ctx.id}-decision`;
  if (input.outsideStackChoice) {
    r.canImportLibrary = gate.canImportLibrary ?? false;
    r.outsideStackChoice = {
      digest: gate.digest,
      choice: input.outsideStackChoice,
      replacement: input.stackReplacement ?? null,
      stacks: gate.outsideStacks ?? [],
    };
    if (input.outsideStackChoice === "wait") {
      input = { ...input, decision: "request_changes", revise: "plan", comment: "library_update_required" };
    }
    if (input.outsideStackChoice === "change") {
      input = { ...input, decision: "request_changes", revise: "design", comment: input.stackReplacement };
      r.designFeedback = input.stackReplacement ?? null;
    }
  }
  const pr = latestArtifact(s, r, "pr");
  const decided: GateView = {
    ...gate,
    state: "decided",
    decisionId,
    decision: input.decision,
    actor: ctx.actor,
    decidedAt: ctx.at,
    comment: input.comment?.trim() || null,
    active: true,
    approval: {
      actor_id: ctx.actor,
      base_sha: r.baseSha,
      decision: input.decision === "approve" ? "approved" : "rejected",
      digest: gate.digest,
      evidence_digest: gate.gate === "pr" ? gate.digest : null,
      gate: gate.gate,
      gate_run_id: gate.gateRunId,
      head_sha: gate.gate === "pr" ? r.headSha : null,
      pr_number: pr?.content.kind === "pr" && gate.gate === "pr" ? pr.content.value.number : null,
      project_id: s.projectId,
      repo: gate.gate === "pr" ? "fixture/workspace" : null,
      request_id: r.data.request_id,
      revision: gate.targetRevision,
      target_branch: gate.gate === "pr" ? "main" : null,
      target_id: r.data.request_id,
    },
  };
  s.gates[s.gates.indexOf(gate)] = decided;
  const run = s.stageRuns.find((run) => run.data.stage_run_id === gate.gateRunId);
  if (run) run.data.status = input.decision === "approve" ? "succeeded" : "failed";
  touch(r, ctx.at);
  if (input.outsideStackChoice === "wait") {
    decided.active = false;
    r.data.status = "cancelled";
    r.currentStageId = null;
    r.blockedReason = "library_update_required";
    s.tasks
      .filter((t) => t.data.request_id === r.data.request_id)
      .forEach((t) => {
        t.data.status = "cancelled";
      });
    s.stageRuns
      .filter(
        (v) =>
          v.data.request_id === r.data.request_id &&
          ["queued", "running", "waiting_approval"].includes(v.data.status),
      )
      .forEach((v) => {
        v.data.status = "cancelled";
      });
    return decisionId;
  }
  if (input.decision === "request_changes") {
    if (gate.gate === "plan") {
      supersedeGates(s, r.data.request_id, ctx.at);
      goTo(s, r, input.revise === "design" ? stageWithOutput("system_design") : stageWithOutput("plan"), ctx);
      if (input.revise === "design") {
        while (r.currentStageId && registry.stages[r.currentStageId].kind !== "gate") {
          finishStage(s, r, ctx, input.comment?.trim() ?? null);
          r.cursor++;
          enterStage(s, r, ctx);
        }
      } else {
        finishStage(s, r, ctx, input.comment?.trim() ?? null);
        r.cursor++;
        enterStage(s, r, ctx);
      }
    } else if (gate.gate === "design") {
      s.gates.forEach((g) => {
        if (g.requestId === r.data.request_id && g.gate === "design" && g.decision) {
          g.active = false;
          g.closedAt = ctx.at;
          g.closedReason = "superseded";
        }
      });
      goTo(s, r, registry.workflows[r.workflow].design.stages[0], ctx);
      r.designFeedback = input.comment?.trim() ?? null;
    } else {
      s.gates.forEach((g) => {
        if (g.requestId === r.data.request_id && g.gate === "pr" && g.decision) {
          g.active = false;
          g.closedAt = ctx.at;
          g.closedReason = "superseded";
        }
      });
      r.headSha = sha([r.headSha, ctx.id, input.comment]);
      r.merge = null;
      s.tasks
        .filter((t) => t.data.request_id === r.data.request_id && t.data.status !== "cancelled")
        .forEach((t) => {
          t.data.status = "queued";
        });
      goTo(s, r, registry.workflows[r.workflow].per_task[0], ctx);
    }
  } else if (gate.gate === "pr") {
    r.merge = { state: "waiting_github", receipt: null, sha: null };
    r.data.status = "pr_open";
  } else {
    r.cursor++;
    enterStage(s, r, ctx);
  }
  return decisionId;
}

export function supersedeGates(s: StudioSnapshot, requestId: string, at: string) {
  for (const gate of s.gates.filter((g) => g.requestId === requestId && g.gate !== "plan")) {
    if (gate.decision) gate.active = false;
    else gate.state = "closed";
    const run = s.stageRuns.find((r) => r.data.stage_run_id === gate.gateRunId);
    if (run?.data.status === "waiting_approval") run.data.status = "cancelled";
    gate.closedAt = at;
    gate.closedReason = "superseded";
  }
}
