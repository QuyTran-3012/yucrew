import { expect, it } from "vitest";
import { pendingGates } from "../studio-client";
import { reduce } from "./reducer";
import { seed } from "./dataset";
import { approve, requestChanges, currentStage, withBlockingFinding, freeze } from "./test-helpers";
it("records one decision for a repeated key", () => {
  const a = approve("AP-PLAN-1", { idempotencyKey: "k1" });
  const once = reduce(seed, a).next;
  expect(reduce(once, a).next).toEqual(once);
});
it("rejects an old revision without changing state", () => {
  const r = reduce(seed, approve("AP-PLAN-1", { revision: 1 }));
  expect(r.result).toEqual({ kind: "stale", currentRevision: 2 });
  expect(r.next).toEqual(seed);
});
it("does not approve a PR with a blocking finding", () => {
  expect(reduce(withBlockingFinding(seed), approve("AP-PR-1")).result.kind).toBe("blocked");
});
it("requires a comment when requesting changes", () => {
  expect(reduce(seed, requestChanges("AP-DESIGN-1", { comment: " " })).result.kind).toBe("blocked");
});
it("moves small-change from plan approval to implement", () => {
  expect(currentStage(reduce(seed, approve("AP-PLAN-1")).next, "REQ-071")).toBe("implement");
});
it("does not mutate frozen input and emits exactly one event", () => {
  const s = freeze(structuredClone(seed));
  const r = reduce(s, approve("AP-PLAN-1"));
  expect(r.result.kind).toBe("recorded");
  expect(r.next.streamSeq).toBe(s.streamSeq + 1);
  expect(r.next.events.length).toBe(s.events.length + 1);
  expect(s).toEqual(seed);
});
it("checks project, replay, precondition and stale in order", () => {
  const a = approve("AP-PLAN-1");
  const once = reduce(seed, a);
  expect(reduce(once.next, a).result).toEqual(once.result);
  expect(reduce(once.next, approve("AP-PLAN-1", { comment: "different" })).result.kind).toBe("conflict");
  expect(reduce(seed, approve("AP-PLAN-1", { projectId: "foreign", etag: "" })).result).toEqual({
    kind: "blocked",
    reasons: ["project_unavailable"],
  });
  expect(reduce(seed, approve("AP-PLAN-1", { revision: 1, etag: "" })).result.kind).toBe(
    "precondition_required",
  );
  expect(reduce(once.next, approve("AP-PLAN-1", { idempotencyKey: "second" })).result.kind).toBe("stale");
});
it("blocked commands do not consume keys and request_changes ignores approve blockers", () => {
  const blocked = reduce(withBlockingFinding(seed), approve("AP-PR-1"));
  expect(blocked.next).toEqual(withBlockingFinding(seed));
  const r = reduce(blocked.next, requestChanges("AP-PR-1"));
  expect(r.result.kind).toBe("recorded");
  expect(currentStage(r.next, "REQ-075")).toBe("implement");
});
it("replans visibly and retains earlier revisions and rejected gate", () => {
  const r = reduce(seed, requestChanges("AP-PLAN-1", { comment: "Thêm kiểm thử đường dẫn dài" }));
  expect(r.result.kind).toBe("recorded");
  const request = r.next.requests.find((r) => r.data.key === "REQ-071")!;
  expect(request.plans.map((p) => p.data.version)).toEqual([1, 2, 3]);
  expect(request.plans.at(-1)?.data.tasks[0].goal).toContain("Thêm kiểm thử đường dẫn dài");
  expect(r.next.gates.find((g) => g.gateRunId === "AP-PLAN-1")?.decision).toBe("request_changes");
  expect(pendingGates(r.next).filter((g) => g.requestId === request.data.request_id)).toHaveLength(1);
});
it("design rejection starts another design revision", () => {
  const r = reduce(seed, requestChanges("AP-DESIGN-1"));
  expect(r.result.kind).toBe("recorded");
  expect(currentStage(r.next, "REQ-074")).toBe("ui_design");
});
