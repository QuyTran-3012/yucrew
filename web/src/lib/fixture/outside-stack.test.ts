import { expect, it } from "vitest";
import { createHarness } from "./test-harness";
import { resolveStages } from "../registry";
import { reduce } from "./reducer";
import { publicSnapshot } from "./state";

it.each(["continue", "change", "wait"] as const)(
  "records %s once against the plan digest",
  async (choice) => {
    const h = createHarness();
    const s = await h.client.snapshot(h.projectId);
    const gate = s.gates.find((g) => g.gateRunId === "AP-PLAN-1")!;
    gate.outsideStacks = [
      { id: "vue", name: "vue", version: "2", library_id: null, in_library: false, reason: "Legacy UI" },
    ];
    gate.canImportLibrary = true;
    const original = s.requests.find((r) => r.data.request_id === gate.requestId)!;
    original.workflow = "feature";
    original.flags = { ...original.flags, design_choice: "always", design: "delta" };
    original.steps = resolveStages(
      "feature",
      original.flags,
      s.tasks.filter((t) => t.data.request_id === gate.requestId).map((t) => t.data.key),
    );
    const input = {
      projectId: h.projectId,
      requestId: gate.requestId,
      gateRunId: gate.gateRunId,
      gate: gate.gate,
      revision: gate.revision,
      etag: gate.etag,
      digest: gate.digest,
      decision: "approve" as const,
      idempotencyKey: "outside",
      outsideStackChoice: choice,
      ...(choice === "change" ? { stackReplacement: "Vue 3" } : {}),
    };
    const action = {
      operation: "decide" as const,
      input,
      id: "outside",
      at: "2027-01-01T00:00:00Z",
      actor: "owner",
    };
    expect(reduce(s, { ...action, input: { ...input, outsideStackChoice: undefined } }).result).toEqual({
      kind: "blocked",
      reasons: ["outside_stack_choice_required"],
    });
    const result = reduce(s, action);
    expect(result.result.kind).toBe("recorded");
    expect(reduce(result.next, action).result).toEqual(result.result);
    const r = result.next.requests.find((r) => r.data.request_id === gate.requestId)!;
    expect(r.outsideStackChoice?.digest).toBe(gate.digest);
    if (choice === "wait") expect(r.data.status).toBe("cancelled");
    if (choice === "change") expect(r.designFeedback).toBe("Vue 3");
    if (choice === "wait") {
      const recreation = {
        operation: "recreate-library" as const,
        id: "new",
        at: action.at,
        actor: "owner",
        input: {
          projectId: h.projectId,
          requestId: r.data.request_id,
          revision: r.revision,
          etag: r.etag,
          idempotencyKey: "new",
        },
      };
      const recreated = reduce(result.next, recreation);
      expect(recreated.result.kind).toBe("recorded");
      expect(reduce(recreated.next, recreation).result).toEqual(recreated.result);
      const newRequest = recreated.next.requests.find((row) => row.data.request_id === "new-request")!;
      expect(newRequest.flags.design_choice).toBe("always");
      expect(newRequest.plans).toHaveLength(1);
      expect(newRequest.plans[0].data.digest).not.toBe(gate.digest);
      const newGates = recreated.next.gates.filter((row) => row.requestId === newRequest.data.request_id);
      expect(newGates).toHaveLength(1);
      expect(newGates[0].state).toBe("pending");
      expect(newGates[0].decision).toBeUndefined();
      expect(
        recreated.next.artifacts.some(
          (row) => row.data.request_id === newRequest.data.request_id && row.content.kind === "system_design",
        ),
      ).toBe(true);
    }
    if (choice === "continue") {
      r.plans.at(-1)!.data.digest = "changed";
      expect(
        publicSnapshot(result.next).requests.find((row) => row.data.request_id === r.data.request_id)
          ?.outsideStackChoice,
      ).toBeNull();
    }
  },
);
