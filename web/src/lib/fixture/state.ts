import type { CommandResult, StudioSnapshot } from "../studio-client";
export type RecordedValue =
  | { threadId: string; revision: number }
  | { decisionId: string }
  | { requestId: string; revision: number }
  | { key: string };
export type AnyResult = CommandResult<RecordedValue>;
export type Receipt = {
  operation: string;
  key: string;
  body: string;
  result: { kind: "recorded"; value: RecordedValue };
};
export type FixtureSnapshot = StudioSnapshot & {
  receipts: Receipt[];
  scaffoldPreview?: import("../studio-client").BootstrapPreview;
  designThreads?: import("./design-threads").Thread[];
};
export function canonical(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonical).join(",")}]`;
  if (value !== null && typeof value === "object")
    return `{${Object.entries(value)
      .filter(([, v]) => v !== undefined)
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([k, v]) => `${JSON.stringify(k)}:${canonical(v)}`)
      .join(",")}}`;
  return JSON.stringify(value) ?? "null";
}
export function receiptsOf(state: StudioSnapshot): Receipt[] {
  if ("receipts" in state && Array.isArray(state.receipts)) return state.receipts;
  return [];
}
export function publicSnapshot(state: FixtureSnapshot): StudioSnapshot {
  const { receipts, designThreads, scaffoldPreview, ...result } = structuredClone(state);
  for (const r of result.requests) {
    if (r.outsideStackChoice && r.plans.at(-1)?.data.digest !== r.outsideStackChoice.digest)
      r.outsideStackChoice = null;
  }
  for (const gate of result.gates) {
    if (
      gate.gate === "design" &&
      gate.state === "pending" &&
      designThreads?.some((t) => t.requestId === gate.requestId && t.status === "open")
    )
      gate.blockers = [...new Set([...gate.blockers, "design_threads_open" as const])];
  }
  void receipts;
  void scaffoldPreview;
  return result;
}
// Non-cryptographic, content-derived hashes for simulated fixture identifiers only.
export function digest(value: unknown): string {
  const body = canonical(value);
  let result = "";
  for (let seed = 0; seed < 8; seed++) {
    let hash = 2166136261 ^ Math.imul(seed + 1, 2654435761);
    for (let i = 0; i < body.length; i++) hash = Math.imul(hash ^ body.charCodeAt(i), 16777619);
    result += (hash >>> 0).toString(16).padStart(8, "0");
  }
  return result;
}
export function sha(value: unknown): string {
  return digest(value).slice(0, 40);
}
export function requireSha(value: string | null): string {
  if (value === null) throw new Error("missing_sha");
  return value;
}
export function etag(id: string, revision: number): string {
  return `"${digest(id).slice(0, 24)}:${revision}"`;
}
export function emptySnapshot(projectId: string): FixtureSnapshot {
  return {
    projectId,
    projectName: projectId === "fixture-sandbox" ? "Agent Kit" : "Notes",
    repositoryHasCode: null,
    streamSeq: 0,
    requests: [],
    tasks: [],
    gates: [],
    stageRuns: [],
    attempts: [],
    artifacts: [],
    events: [],
    managerDecisions: [],
    fleet: [],
    commandLog: [],
    diffs: [],
    prChecks: [],
    receipts: [],
  };
}
