import { describe, expect, it } from "vitest";
import {
  isRequestable,
  registry,
  resolveStages,
  stageLabel,
  stageWithOutput,
  workflowLabel,
} from "./registry";

const planning = ["context_pack", "intake", "plan", "gate_plan"];
const design = ["ui_design", "ui_prototype", "design_check", "gate_design"];
const final = ["verify", "browser_qa", "security", "review", "open_pr", "gate_pr", "learn"];
describe("workflow resolution matches the Python resolver", () => {
  for (const workflow of ["small-change", "feature", "bugfix", "refactor", "ui-feature"]) {
    for (const touches_ui of [false, true]) {
      for (const has_approved_baseline of [false, true]) {
        it(`${workflow}, UI ${touches_ui}, baseline ${has_approved_baseline}`, () => {
          const flags = { touches_ui, touches_backend: true, has_approved_baseline };
          if (workflow === "ui-feature" && !touches_ui) {
            expect(() => resolveStages(workflow, flags, ["TASK-1", "TASK-2"])).toThrow("missing_ui_task");
            return;
          }
          const steps = resolveStages(workflow, flags, ["TASK-1", "TASK-2"]);
          expect(steps.map((s) => s.stageId)).toEqual([
            ...(workflow === "small-change" ? ["context_pack", "plan", "gate_plan"] : planning),
            ...(workflow === "bugfix" ? ["reproduce", "reproduce"] : []),
            ...design,
            "implement",
            "verify",
            "implement",
            "verify",
            ...final,
          ]);
          const skipped = steps.filter((s) => s.skipped);
          const skipDesign = !touches_ui || workflow === "refactor" || has_approved_baseline;
          expect(skipped.map((s) => s.stageId)).toEqual([
            ...(skipDesign ? design : []),
            ...(!touches_ui ? ["browser_qa"] : []),
          ]);
          expect(skipped.every((s) => s.reason !== null)).toBe(true);
          expect(steps.filter((s) => s.stageId === "verify").map((s) => [s.scope, s.taskKey])).toEqual([
            ["task", "TASK-1"],
            ["task", "TASK-2"],
            ["request", null],
          ]);
          expect(registry.workflows[workflow].name).toBe(workflow);
        });
      }
    }
  }
});
it("resolves the generated workflow with the same gates and no model-written code", () => {
  const flags = { touches_ui: false, touches_backend: false, has_approved_baseline: false };
  const steps = resolveStages("scaffold", flags, ["TASK-001"]);
  expect(steps.map((s) => s.stageId)).toEqual([
    ...["context_pack", "scaffold_plan", "gate_plan"],
    ...design,
    ...["scaffold_code", "verify"],
    ...final,
  ]);
  expect(isRequestable("scaffold")).toBe(false);
  expect(isRequestable("feature")).toBe(true);
  expect(stageWithOutput("plan")).toBe("plan");
  expect(stageWithOutput("diff")).not.toBe("scaffold_code");
});
it("rejects malformed registry fields instead of trusting an unknown value", async () => {
  const { parseRegistry } = await import("./registry");
  expect(() => parseRegistry({ digest: "invalid", stages: {}, workflows: {} })).toThrow();
  const broken = structuredClone(registry);
  const first = Object.values(broken.stages)[0];
  first.inputs = [];
  expect(() => parseRegistry({ ...broken, unexpected: true })).toThrow();
  const role = { cli: ["other"], tier: "strong" };
  expect(() =>
    parseRegistry({ ...structuredClone(registry), route_rules: { roles: { developer: role } } }),
  ).toThrow();
  expect(() =>
    parseRegistry({
      ...broken,
      stages: { invalid: { ...first, budget: { max_minutes: -1, max_tokens: null } } },
    }),
  ).toThrow();
});
it("carries the CLI order of every role", () => {
  expect(registry.route_rules?.roles.developer.cli[0]).toBe("codex");
  expect(registry.route_rules?.roles.reviewer.cli[0]).toBe("claude");
});
it("labels stages in both languages without a second list", () => {
  expect(stageLabel("browser_qa", "en")).toBe("Browser QA");
  expect(stageLabel("open_pr", "en")).toBe("Open PR");
  expect(stageLabel("context_pack", "vi")).toBe(registry.stages.context_pack.label);
  expect(stageLabel("not_registered", "vi")).toBe("Not registered");
  expect(workflowLabel("ui-feature")).toBe("UI feature");
});
