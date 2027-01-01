import { designSample } from "@/features/system-design/sample";
import type { StudioSnapshot } from "../studio-client";
import { resolveStages } from "../registry";
import { digest } from "./state";
import { orderedTasks } from "./tasks";

/** Dữ liệu mẫu cho tình huống Vue 2 nằm ngoài Library chỉ hỗ trợ Vue 3. */
export function outsideStackDemo(s: StudioSnapshot) {
  const gate = s.gates.find((g) => g.gateRunId === "AP-PLAN-1");
  const r = s.requests.find((r) => r.data.request_id === gate?.requestId);
  if (!gate || !r || r.outsideStackChoice || gate.state !== "pending") return;
  const value = structuredClone(designSample);
  value.scope = "delta";
  value.stack = [
    {
      id: "vue",
      name: "vue",
      version: "2",
      library_id: "vue",
      in_library: false,
      reason: "The existing UI uses Vue 2; the Library supports Vue 3.",
    },
  ];
  const base = s.artifacts.find((a) => a.data.request_id === r.data.request_id);
  if (base && !s.artifacts.some((a) => a.data.id === "outside-stack-design")) {
    s.artifacts.push({
      ...structuredClone(base),
      data: {
        ...base.data,
        id: "outside-stack-design",
        kind: "system_design",
        sha256: digest(value),
        created_at: gate.openedAt,
      },
      content: { kind: "system_design", value },
    });
    const attempt = s.attempts.find((a) => a.data.attempt_id === base.data.attempt_id);
    attempt?.outputArtifactIds.push("outside-stack-design");
  }
  r.workflow = "feature";
  r.flags = { ...r.flags, design_choice: "always", design: "delta" };
  r.steps = resolveStages(
    r.workflow,
    r.flags,
    orderedTasks(r.plans.at(-1)!.data).map((t) => t.key),
  );
  const run = s.stageRuns.find((v) => v.data.stage_run_id === gate.gateRunId);
  if (run) r.cursor = r.steps.findIndex((step) => step.stageId === run.data.stage_id);
  gate.outsideStacks = value.stack;
  gate.canImportLibrary = true;
  const plan = r.plans.find((p) => p.data.digest === gate.digest);
  if (plan) {
    plan.data.design_digest = digest(value);
    const artifact = s.artifacts.find((a) => a.data.id === plan.artifactId);
    if (artifact?.content.kind === "plan") artifact.content.value = structuredClone(plan.data);
  }
}
