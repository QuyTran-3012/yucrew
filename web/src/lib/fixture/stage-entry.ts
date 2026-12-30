import type { GateKind, StageId, SystemRecord } from "@/generated/contracts";
import type { GateView, RequestView, StudioSnapshot } from "../studio-client";
import { registry, stageDefinition } from "../registry";
import { latestArtifact } from "./artifacts";
import { digest, etag } from "./state";
import { req071Usage } from "./usage";
export type Context = { at: string; id: string; actor: string };
export function gateKind(request: RequestView, id: StageId): GateKind {
  const workflow = registry.workflows[request.workflow];
  return workflow.planning.includes(id) ? "plan" : workflow.design.stages.includes(id) ? "design" : "pr";
}
export function systemRecord(
  s: StudioSnapshot,
  r: RequestView,
  runId: string,
  ctx: Context,
  kind: SystemRecord["kind"],
): SystemRecord {
  return {
    record_id: `${ctx.id}-${kind}`,
    kind,
    project_id: s.projectId,
    request_id: r.data.request_id,
    stage_run_id: runId,
    revision: r.revision,
    digest: digest([ctx.id, kind, r.headSha]),
    active: true,
    actor_id: ctx.actor,
    authorized_actor_id: ctx.actor,
    gate_run_id: kind === "merge_receipt" ? runId : null,
    producer: "worker",
  };
}
export function openGate(s: StudioSnapshot, r: RequestView, ctx: Context, alias?: string): GateView {
  if (!r.currentStageId) throw new Error("missing_current_stage");
  const kind = gateKind(r, r.currentStageId);
  const id = alias ?? `${ctx.id}-gate-${s.gates.length}`;
  const revision =
    kind === "plan" ? r.plans.at(-1)!.revision : kind === "design" ? r.designs.at(-1)!.revision : r.revision;
  const digestValue =
    kind === "plan"
      ? r.plans.at(-1)!.data.digest
      : kind === "design"
        ? r.designs.at(-1)!.digest
        : latestArtifact(s, r, "evidence")!.data.sha256;
  const gate: GateView = {
    state: "pending",
    projectId: s.projectId,
    requestId: r.data.request_id,
    gateRunId: id,
    gate: kind,
    targetRevision: revision,
    revision,
    etag: etag(id, revision),
    digest: digestValue,
    openedAt: ctx.at,
    blockers: [],
  };
  if (kind === "plan") {
    const workflow = registry.workflows[r.workflow];
    const cli = [
      ...(workflow.after_plan ?? []),
      ...workflow.design.stages,
      ...workflow.per_task,
      ...workflow.final.stages,
    ]
      .map((id) => stageDefinition(id).cli)
      .find((value) => value !== null);
    if (cli)
      gate.runtime = {
        cli: cli.default,
        available: true,
        reason: null,
      };
  }
  s.gates.push(gate);
  s.stageRuns.push({
    revision,
    etag: etag(id, revision),
    data: {
      project_id: s.projectId,
      request_id: r.data.request_id,
      stage_run_id: id,
      stage_id: r.currentStageId,
      scope: "request",
      task_id: null,
      revision,
      status: "waiting_approval",
    },
  });
  r.data.status = kind === "pr" ? "pr_open" : "waiting_approval";
  return gate;
}
export function enterStage(s: StudioSnapshot, r: RequestView, ctx: Context, alias?: string) {
  while (r.cursor < r.steps.length && r.steps[r.cursor].skipped) {
    const step = r.steps[r.cursor];
    const id = `${ctx.id}-skip-${s.stageRuns.length}`;
    s.stageRuns.push({
      revision: 1,
      etag: etag(id, 1),
      data: {
        project_id: s.projectId,
        request_id: r.data.request_id,
        stage_run_id: id,
        stage_id: step.stageId,
        scope: step.scope,
        task_id: null,
        revision: 1,
        status: "skipped",
      },
    });
    r.cursor++;
  }
  const step = r.steps[r.cursor];
  if (!step) {
    r.currentStageId = null;
    return;
  }
  r.currentStageId = step.stageId;
  const def = stageDefinition(step.stageId);
  if (def.kind === "gate") {
    openGate(s, r, ctx, alias);
    return;
  }
  const runId = `${ctx.id}-run-${s.stageRuns.length}`;
  const attemptId = `${runId}-attempt`;
  const task = step.taskKey
    ? s.tasks.find((t) => t.data.request_id === r.data.request_id && t.data.key === step.taskKey)
    : undefined;
  s.stageRuns.push({
    revision: 1,
    etag: etag(runId, 1),
    data: {
      project_id: s.projectId,
      request_id: r.data.request_id,
      stage_run_id: runId,
      stage_id: step.stageId,
      scope: step.scope,
      task_id: task?.data.task_id ?? null,
      revision: 1,
      status: "running",
    },
  });
  const llm = def.kind === "llm";
  const model = llm
    ? def.cli?.default === "claude"
      ? "claude-sonnet-4-5 (simulated)"
      : "gpt-6-luna (simulated)"
    : null;
  const missing = r.data.key === "REQ-078" && llm;
  const unknownCache = r.data.key === "REQ-079" && llm;
  const usage =
    !llm || missing
      ? null
      : r.data.key === "REQ-071" &&
          def.outputs.some((o) => o.name === "diff") &&
          task?.data.key === r.plans.at(-1)?.data.tasks[0].key &&
          !s.attempts.some((a) => a.usage?.some((u) => u.source_namespace === "req071"))
        ? req071Usage()
        : [
            {
              provider: "simulated",
              source_namespace: "notes",
              provider_call_id: attemptId,
              model,
              cli: def.cli?.default ?? null,
              input_uncached: 4200,
              input_total: unknownCache ? null : 5800,
              cache_read: unknownCache ? null : 1600,
              cache_write: unknownCache ? null : 0,
              output_total: 850,
              reasoning_output: 120,
              cache_status: unknownCache ? "missing" : "complete",
              total_status: unknownCache ? "partial" : "complete",
            } satisfies import("@/generated/contracts").UsageRecord,
          ];
  s.attempts.push({
    revision: 1,
    etag: etag(attemptId, 1),
    data: {
      attempt_id: attemptId,
      stage_run_id: runId,
      cli: llm ? (def.cli?.default ?? null) : null,
      model,
      generation: 1,
      policy_epoch: 1,
      lease_expires_at: null,
      error_kind: null,
    },
    startedAt: ctx.at,
    endedAt: null,
    usage:
      usage?.map((u) => ({
        ...u,
        input_total:
          u.input_total ??
          (u.cache_read !== null && u.cache_read !== undefined
            ? (u.input_uncached ?? 0) + u.cache_read + (u.cache_write ?? 0)
            : null),
        cache_status: u.cache_status ?? "complete",
        total_status: u.total_status ?? "complete",
        project_id: s.projectId,
        request_id: r.data.request_id,
        stage_run_id: runId,
        attempt_id: attemptId,
        task_id: task?.data.task_id ?? null,
      })) ?? null,
    budget: def.budget ?? null,
    inputArtifactIds: s.artifacts
      .filter((a) => a.data.request_id === r.data.request_id)
      .map((a) => a.data.id),
    outputArtifactIds: [],
    checkpoint: null,
    commands: [
      {
        command: llm ? "Simulate the approved notes task" : "npm test -- note-list",
        result: null,
        exitCode: null,
        durationSeconds: null,
      },
    ],
    reservedTokens: llm ? (def.budget?.max_tokens ?? null) : null,
    pendingTokens: null,
    switchRefused: null,
    accountLabel: null,
    route: null,
  });
  if (task) task.data.status = "running";
  r.data.status = r.merge?.state === "merged" ? "merged" : "running";
}
