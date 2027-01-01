import type { RequestView, StudioSnapshot } from "../studio-client";
import { registry, stageDefinition, stageId } from "../registry";
import { addArtifact, latestArtifact } from "./artifacts";
import { makePlan } from "./content/plan";
import { outputContent } from "./content/outputs";
import { digest, etag, requireSha } from "./state";
import { reconcileTasks } from "./tasks";
import { diffForTask, mergeCheckCodes } from "./content/project";
import { enterStage, systemRecord, type Context } from "./stage-entry";
export function touch(request: RequestView, at: string) {
  request.updatedAt = at;
}
export function finishStage(s: StudioSnapshot, r: RequestView, ctx: Context, feedback: string | null = null) {
  const run = s.stageRuns.findLast(
    (run) => run.data.request_id === r.data.request_id && run.data.status === "running",
  );
  if (!run) throw new Error("missing_run");
  const attempt = s.attempts.findLast((a) => a.data.stage_run_id === run.data.stage_run_id);
  if (!attempt) throw new Error("missing_attempt");
  const def = stageDefinition(run.data.stage_id);
  const outputs = [
    ...def.outputs,
    ...(def.conditional_outputs ?? []).filter((g) => g.workflow === r.workflow).flatMap((g) => g.outputs),
  ];
  for (const output of outputs) {
    if (output.class === "system_ref") {
      if (output.name === "checkpoint")
        attempt.checkpoint = systemRecord(s, r, run.data.stage_run_id, ctx, "checkpoint");
      continue;
    }
    if (output.name === "evidence") continue;
    const content =
      output.name === "plan"
        ? ({
            kind: "plan",
            value: makePlan(s, r, (r.plans.at(-1)?.revision ?? 0) + 1, feedback),
          } satisfies import("../studio-client").ArtifactData)
        : outputContent(output.name, s, r, run.data.scope, r.steps[r.cursor]?.taskKey ?? undefined);
    const artifact = addArtifact(
      s,
      r,
      run.data.stage_run_id,
      attempt.data.attempt_id,
      content,
      ctx.at,
      `${attempt.data.attempt_id}-${output.name}`,
      output.name,
    );
    attempt.outputArtifactIds.push(artifact.data.id);
    if (content.kind === "plan") {
      r.plans.push({
        data: structuredClone(content.value),
        revision: content.value.version,
        etag: etag(artifact.data.id, content.value.version),
        artifactId: artifact.data.id,
        createdAt: ctx.at,
      });
      reconcileTasks(s, r, content.value);
    }
    if (content.kind === "system_design_review")
      r.designReview = {
        state: "reviewed",
        findings: content.value.findings.map((finding) => ({ ...finding })),
        sameCli: content.value.same_cli,
        leftAfterRepair: false,
      };
    if (output.name === "design_spec")
      r.designs.push({
        revision: (r.designs.at(-1)?.revision ?? 0) + 1,
        etag: etag(artifact.data.id, 1),
        digest: digest([content, r.designs.length]),
        artifactIds: [artifact.data.id],
        createdAt: ctx.at,
        feedback: r.designFeedback,
      });
    else if (registry.workflows[r.workflow].design.stages.includes(run.data.stage_id) && r.designs.at(-1))
      r.designs.at(-1)!.artifactIds.push(artifact.data.id);
    const design = r.designs.at(-1);
    if (design && registry.workflows[r.workflow].design.stages.includes(run.data.stage_id)) {
      const parts = design.artifactIds.map((id) => s.artifacts.find((a) => a.data.id === id)!);
      // Cửa Design duyệt đúng digest của lượt kiểm, giống máy chủ.
      design.digest =
        parts.findLast((a) => a.content.kind === "design_check")?.data.sha256 ??
        digest(parts.map((a) => a.data.sha256));
    }
    if (output.name === "diff" || output.name === "pr")
      s.diffs.push({
        revision: 1,
        etag: etag(artifact.data.id, 1),
        requestId: r.data.request_id,
        headSha: requireSha(r.headSha),
        ...diffForTask(r, r.steps[r.cursor]?.taskKey ?? undefined),
      });
    if (output.name === "pr")
      for (const code of mergeCheckCodes)
        s.prChecks.push({
          revision: 1,
          etag: etag(`${artifact.data.id}-${code}`, 1),
          requestId: r.data.request_id,
          headSha: requireSha(r.headSha),
          code,
          passed: true,
        });
  }
  if (def.outputs.some((o) => o.name === "review")) finalizeEvidence(s, r, ctx);
  const check = latestArtifact(s, r, "design_check");
  const failed =
    def.outputs.some((o) => o.name === "design_check") &&
    check?.content.kind === "design_check" &&
    !check.content.value.passed;
  run.data.status = failed ? "failed" : "succeeded";
  attempt.data.error_kind = failed ? "design_check_fail" : null;
  attempt.endedAt = ctx.at;
  attempt.commands.forEach((c) => {
    c.result = failed
      ? "Simulated: replace hardcoded spacing with the approved token"
      : "Simulated: approved checks passed";
    c.exitCode = failed ? 1 : 0;
    c.durationSeconds = 2.6;
  });
  attempt.reservedTokens = null;
  attempt.pendingTokens =
    def.kind === "llm" && (attempt.usage === null || attempt.usage.some((u) => u.total_status !== "complete"))
      ? (def.budget?.max_tokens ?? null)
      : null;
  if (attempt.checkpoint && run.data.task_id) {
    const task = s.tasks.find((t) => t.data.task_id === run.data.task_id);
    if (task) task.data.status = "completed";
  }
}
function finalizeEvidence(s: StudioSnapshot, r: RequestView, ctx: Context) {
  const verify = latestArtifact(s, r, "verify");
  if (!verify) throw new Error("missing_verify");
  const owner = s.attempts.find((a) => a.data.attempt_id === verify.data.attempt_id);
  if (!owner) throw new Error("missing_verify_attempt");
  const artifact = addArtifact(
    s,
    r,
    verify.data.stage_run_id,
    owner.data.attempt_id,
    outputContent("evidence", s, r, "request"),
    ctx.at,
    `${ctx.id}-evidence`,
  );
  owner.outputArtifactIds.push(artifact.data.id);
}
export function goTo(s: StudioSnapshot, r: RequestView, id: string, ctx: Context, taskKey?: string) {
  r.cursor = r.steps.findIndex(
    (step) => step.stageId === stageId(id) && !step.skipped && (!taskKey || step.taskKey === taskKey),
  );
  if (r.cursor < 0) throw new Error("unresolved_stage");
  enterStage(s, r, ctx);
}
