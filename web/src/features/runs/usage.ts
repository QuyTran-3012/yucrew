import type { UsageRecord } from "@/generated/contracts";
import { stageDefinition } from "@/lib/registry";
import type { AttemptView, RequestView, StudioSnapshot } from "@/lib/studio-client";

export function summarizeUsage(groups: (UsageRecord[] | null)[]) {
  let used: number | null = null;
  let partial = false;
  const receipts = new Map<string, UsageRecord>();
  let unkeyed = 0;
  const score = (record: UsageRecord) =>
    Number(record.input_total != null) +
    Number(record.output_total != null) +
    Number(record.total_status !== "partial" && record.total_status !== "missing");
  for (const group of groups) {
    if (!group?.length) {
      partial = true;
      continue;
    }
    for (const record of group) {
      const id = record.provider_call_id ?? record.adapter_call_key ?? record.usage_id;
      const key = id
        ? JSON.stringify([record.provider, record.source_namespace ?? record.adapter_namespace, id])
        : `unkeyed-${unkeyed++}`;
      const old = receipts.get(key);
      if (!old || score(record) > score(old)) receipts.set(key, record);
    }
  }
  for (const record of receipts.values()) {
    if (
      record.input_total == null ||
      record.output_total == null ||
      record.total_status === "partial" ||
      record.total_status === "missing"
    )
      partial = true;
    const inputs =
      record.input_total == null
        ? [record.input_uncached, record.cache_read, record.cache_write]
        : [record.input_total];
    for (const value of [...inputs, record.output_total]) if (value != null) used = (used ?? 0) + value;
  }
  return { used, partial };
}
export function requestUsage(snapshot: StudioSnapshot, requestId: string) {
  const runs = snapshot.stageRuns.filter(
    (run) => run.data.request_id === requestId && stageDefinition(run.data.stage_id).kind === "llm",
  );
  const attempts = snapshot.attempts.filter((attempt) =>
    runs.some((run) => run.data.stage_run_id === attempt.data.stage_run_id),
  );
  const sum = (key: "reservedTokens" | "pendingTokens") => {
    const known = attempts.map((attempt) => attempt[key]).filter((n): n is number => n !== null);
    return known.length ? known.reduce((a, b) => a + b, 0) : null;
  };
  return {
    ...summarizeUsage(attempts.map((attempt: AttemptView) => attempt.usage)),
    held: sum("reservedTokens"),
    awaiting: sum("pendingTokens"),
  };
}
/** Skipped steps count in neither number, so every screen shows the same position. */
export function stepProgress(request: Pick<RequestView, "steps" | "cursor">) {
  const counted = (steps: RequestView["steps"]) => steps.filter((step) => !step.skipped).length;
  return { current: counted(request.steps.slice(0, request.cursor + 1)), total: counted(request.steps) };
}
