import type { DecisionInput, StudioSnapshot } from "../studio-client";
import type { Action } from "./reducer";
import { seed } from "./dataset";
export function approve(gateRunId: string, overrides: Partial<DecisionInput> = {}, state = seed): Action {
  const gate = state.gates.find((g) => g.gateRunId === gateRunId);
  if (!gate) throw new Error("missing_test_gate");
  return {
    operation: "decide",
    input: {
      projectId: state.projectId,
      idempotencyKey: "test-key",
      requestId: gate.requestId,
      gateRunId,
      gate: gate.gate,
      revision: gate.revision,
      etag: gate.etag,
      digest: gate.digest,
      decision: "approve",
      ...overrides,
    },
    at: "2026-12-23T08:00:00Z",
    id: "test-command",
    actor: "owner",
  };
}
export function requestChanges(
  gateRunId: string,
  overrides: Partial<DecisionInput> = {},
  state = seed,
): Action {
  return approve(
    gateRunId,
    { decision: "request_changes", comment: "Điều chỉnh phạm vi", ...overrides },
    state,
  );
}
export function currentStage(state: StudioSnapshot, key: string) {
  return state.requests.find((r) => r.data.key === key)?.currentStageId;
}
export function withBlockingFinding(state: StudioSnapshot): StudioSnapshot {
  const copy = structuredClone(state);
  const gate = copy.gates.find((g) => g.gateRunId === "AP-PR-1");
  if (!gate) throw new Error("missing_test_gate");
  gate.blockers.push("blocking_findings");
  return copy;
}
export function freeze<T>(value: T): T {
  if (value && typeof value === "object") {
    Object.freeze(value);
    Object.values(value).forEach(freeze);
  }
  return value;
}
