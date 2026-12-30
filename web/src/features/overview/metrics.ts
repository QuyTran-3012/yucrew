import { stageWithOutput } from "@/lib/registry";
import type { StudioSnapshot } from "@/lib/studio-client";

export function averageUsage(values: { used: number | null; partial: boolean }[]) {
  const known = values.filter((value) => value.used !== null);
  return {
    mean: known.length ? known.reduce((sum, value) => sum + (value.used ?? 0), 0) / known.length : null,
    reported: known.length,
    total: values.length,
    partial: known.some((value) => value.partial),
  };
}

export function firstPass(snapshot: StudioSnapshot) {
  const verify = stageWithOutput("verify");
  const eligible = snapshot.requests.filter((request) =>
    snapshot.stageRuns.some(
      (run) =>
        run.data.request_id === request.data.request_id &&
        run.data.stage_id === verify &&
        (run.data.status === "succeeded" || run.data.status === "failed"),
    ),
  );
  const passed = eligible.filter((request) =>
    snapshot.stageRuns
      .filter((run) => run.data.request_id === request.data.request_id)
      .every(
        (run) =>
          snapshot.attempts.filter((attempt) => attempt.data.stage_run_id === run.data.stage_run_id).length <=
          1,
      ),
  ).length;
  return { passed, total: eligible.length };
}
