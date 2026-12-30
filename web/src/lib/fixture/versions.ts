import type { StudioSnapshot } from "../studio-client";
import { canonical, etag } from "./state";
export function bumpChanged(before: StudioSnapshot, after: StudioSnapshot) {
  function update<T extends { revision: number; etag: string }>(previous: readonly T[], current: T[]) {
    const index = new Map(previous.map((o) => [o.etag, o]));
    for (const view of current) {
      const old = index.get(view.etag);
      if (!old || canonical(old) === canonical(view)) continue;
      view.revision = old.revision + 1;
      view.etag = etag(old.etag, view.revision);
      if ("data" in view && view.data && typeof view.data === "object" && "revision" in view.data)
        view.data.revision = view.revision;
    }
  }
  update(before.requests, after.requests);
  update(before.tasks, after.tasks);
  update(before.stageRuns, after.stageRuns);
  update(before.attempts, after.attempts);
  update(before.gates, after.gates);
  update(before.fleet, after.fleet);
  for (const r of after.requests) {
    const old = before.requests.find((p) => p.data.request_id === r.data.request_id);
    if (old) update(old.designs, r.designs);
  }
  const existing = new Set(before.gates.map((g) => g.gateRunId));
  after.gates = after.gates.map((gate) => {
    if (existing.has(gate.gateRunId)) return gate;
    const request = after.requests.find((r) => r.data.request_id === gate.requestId)!;
    const targetRevision =
      gate.gate === "plan"
        ? request.plans.at(-1)!.revision
        : gate.gate === "design"
          ? request.designs.at(-1)!.revision
          : request.revision;
    return { ...gate, targetRevision };
  });
}
