import type { Plan } from "@/generated/contracts";
import type { RequestView, StudioSnapshot } from "../studio-client";
import { resolveStages, stageDefinition } from "../registry";
import { etag } from "./state";
export function orderedTasks(plan: Plan): Plan["tasks"] {
  const result: Plan["tasks"] = [plan.tasks[0]];
  result.length = 0;
  const pending = new Map(plan.tasks.map((t) => [t.key, t]));
  while (pending.size) {
    const next = [...pending.values()].find((t) =>
      t.depends_on.every((key) => result.some((done) => done.key === key)),
    );
    if (!next) throw new Error("invalid_task_dependencies");
    result.push(next);
    pending.delete(next.key);
  }
  return result;
}
export function reconcileTasks(s: StudioSnapshot, r: RequestView, plan: Plan) {
  const active = orderedTasks(plan);
  const keys = new Set(active.map((t) => t.key));
  for (const old of s.tasks.filter((t) => t.data.request_id === r.data.request_id && !keys.has(t.data.key)))
    old.data.status = "cancelled";
  for (const task of active) {
    const old = s.tasks.find((t) => t.data.request_id === r.data.request_id && t.data.key === task.key);
    if (old) {
      old.title = task.title;
      old.data.status = "planned";
      continue;
    }
    if (s.tasks.some((t) => t.data.key === task.key)) throw new Error("duplicate_task_key");
    const id = `${r.data.request_id}-${task.key}`;
    s.tasks.push({
      data: {
        task_id: id,
        request_id: r.data.request_id,
        project_id: s.projectId,
        key: task.key,
        status: "planned",
        revision: 1,
      },
      revision: 1,
      etag: etag(id, 1),
      title: task.title,
      tokenEstimate: {
        value: Math.round(
          (stageDefinition(r.steps.find((step) => step.scope === "task")?.stageId ?? r.steps[0].stageId)
            .budget?.max_tokens ?? 100000) / 4,
        ),
        estimated: true,
      },
      retryCount: 0,
      retryCounts: { temporary: 0, fix: 0, scope: 0 },
      retryKind: "temporary",
      reconciled: true,
      reservedTokens: null,
      pendingTokens: null,
    });
  }
  r.flags = {
    ...r.flags,
    touches_ui: active.some((t) => t.touches_ui),
    touches_backend: active.some((t) => t.touches_backend),
  };
  r.steps = resolveStages(
    r.workflow,
    r.flags,
    active.map((t) => t.key),
  );
}
export function syncTaskBudgets(s: StudioSnapshot) {
  for (const task of s.tasks) {
    const runs = new Set(
      s.stageRuns.filter((r) => r.data.task_id === task.data.task_id).map((r) => r.data.stage_run_id),
    );
    const attempts = s.attempts.filter((a) => runs.has(a.data.stage_run_id));
    const reserved = attempts.filter((a) => a.reservedTokens !== null);
    const pending = attempts.filter((a) => a.pendingTokens !== null);
    task.reservedTokens = reserved.length
      ? reserved.reduce((sum, a) => sum + (a.reservedTokens ?? 0), 0)
      : null;
    task.pendingTokens = pending.length ? pending.reduce((sum, a) => sum + (a.pendingTokens ?? 0), 0) : null;
    task.reconciled = !pending.length && attempts.every((a) => a.endedAt !== null);
  }
}
