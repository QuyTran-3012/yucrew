import type { StudioSnapshot } from "../studio-client";
import { registry } from "../registry";
import { etag } from "./state";
export function updateFleet(s: StudioSnapshot) {
  const roles = new Map<string, StudioSnapshot["attempts"]>();
  for (const a of s.attempts) {
    const run = s.stageRuns.find((r) => r.data.stage_run_id === a.data.stage_run_id);
    if (!run) continue;
    const role = registry.stages[run.data.stage_id].role;
    const group = roles.get(role) ?? [];
    group.push(a);
    roles.set(role, group);
  }
  s.fleet = [...roles].map(([role, attempts]) => {
    const old = s.fleet.find((row) => row.role === role);
    const llm = attempts.some((a) => a.data.model !== null);
    const incomplete = attempts.some(
      (a) =>
        a.data.model !== null &&
        (a.usage === null || a.usage.some((u) => u.input_total == null || u.output_total == null)),
    );
    return {
      revision: old?.revision ?? 1,
      etag: old?.etag ?? etag(role, 1),
      role,
      executor: llm ? "Model adapter (simulated)" : "Deterministic worker (simulated)",
      status: attempts.some((a) => a.endedAt === null) ? "running" : "idle",
      runs: attempts.length,
      passed: attempts.filter(
        (a) =>
          a.endedAt !== null &&
          !a.data.error_kind &&
          s.stageRuns.some(
            (run) => run.data.stage_run_id === a.data.stage_run_id && run.data.status === "succeeded",
          ),
      ).length,
      tokens: incomplete
        ? null
        : attempts.reduce(
            (sum, a) =>
              sum + (a.usage?.reduce((n, u) => n + (u.input_total ?? 0) + (u.output_total ?? 0), 0) ?? 0),
            0,
          ),
    };
  });
}
