import { z } from "@/lib/zod";
const id = z.string().min(1);
const budget = z
  .object({ max_minutes: z.number().positive(), max_tokens: z.number().int().positive().nullable() })
  .strict();
const condition = z.enum([
  "request.touches_ui",
  "request.touches_backend",
  "request.needs_design",
  "request.needs_system_design",
  "request.needs_design_review",
]);
const output = z
  .object({
    name: id,
    class: z.enum(["structured", "blob", "system_ref"]),
    owner: z.enum(["llm", "worker", "api"]),
  })
  .strict();
const route = z.object({ route: id, max_rounds: z.number().int().min(1).max(2) }).strict();
const stage = z
  .object({
    label: id,
    kind: z.enum(["llm", "deterministic", "gate"]),
    scope: z.enum(["task", "request"]),
    role: id,
    cli: z.object({ default: id }).strict().nullable(),
    model_tier: z.enum(["cheap", "strong"]).nullable(),
    inputs: z.array(id),
    optional_inputs: z.array(id),
    outputs: z.array(output).min(1),
    conditional_outputs: z.array(z.object({ workflow: id, outputs: z.array(output) }).strict()),
    write_mode: z.enum(["read_only", "isolated_copy", "worker_git"]),
    budget: budget.nullable(),
    resume_session_on_fix: z.boolean(),
    on_fail: route.nullable(),
    scope_error: route.nullable(),
  })
  .strict();
const workflow = z
  .object({
    name: id,
    planning: z.array(id),
    planning_when: z.record(id, condition).default({}),
    after_plan: z.array(id),
    design: z.object({ when: condition, stages: z.array(id) }).strict(),
    per_task: z.array(id),
    final: z
      .object({ prepare: z.literal("clean_candidate"), stages: z.array(id), when: z.record(id, condition) })
      .strict(),
    request_sources: z.array(
      z
        .object({
          name: id,
          origin: z.enum(["request", "repo_base", "config", "approved_baseline"]),
          when: condition.nullable(),
        })
        .strict(),
    ),
    baseline_from_base: z.boolean(),
    generated: z.boolean(),
    max_extra_attempts_per_request: z.number().int().positive(),
    budget: budget.nullable(),
  })
  .strict();
const routeRules = z
  .object({
    roles: z.record(
      id,
      z
        .object({
          cli: z.array(z.enum(["claude", "codex"])).min(1),
          tier: z.enum(["cheap", "strong", "risk"]),
        })
        .strict(),
    ),
  })
  .strict();
const schema = z
  .object({
    route_rules: routeRules.nullable().optional(),
    digest: z.string().regex(/^[a-f0-9]{64}$/),
    stages: z.record(id, stage),
    workflows: z.record(id, workflow),
  })
  .strict();
export function parseRegistry(value: unknown): Registry {
  return schema.parse(value);
}

import registrySource from "@contracts/registry.json";
import type { Condition, Registry, Scope, StageDef, StageId } from "@/generated/contracts";

function deepFreeze<T>(value: T): T {
  if (value && typeof value === "object") {
    Object.values(value).forEach(deepFreeze);
    Object.freeze(value);
  }
  return value;
}
export const registry: Registry = deepFreeze(parseRegistry(registrySource));
export type Workflow = keyof typeof registrySource.workflows;
export type RequestFlags = {
  touches_ui: boolean;
  touches_backend: boolean;
  has_approved_baseline: boolean;
  design_choice?: "auto" | "always" | "skip" | null;
  design?: "none" | "delta" | "full" | null;
  design_large?: boolean | null;
};
export type SkipReason =
  | "condition_false_ui"
  | "condition_false_backend"
  | "condition_false_design"
  | "condition_false_system_design"
  | "condition_false_design_review"
  | "refactor_keeps_look"
  | "approved_baseline";
export type ResolvedStep = {
  stageId: StageId;
  scope: Scope;
  taskKey: string | null;
  skipped: boolean;
  reason: SkipReason | null;
};
export function isWorkflow(value: string): value is Workflow {
  return Object.hasOwn(registry.workflows, value);
}
/** Workflows the owner may pick; a generated one is opened only by the project bootstrap. */
export function isRequestable(value: string): value is Workflow {
  return isWorkflow(value) && !registry.workflows[value].generated;
}
export function isStageId(value: string): value is StageId {
  return Object.hasOwn(registry.stages, value);
}
export function stageId(value: string): StageId {
  if (!isStageId(value)) throw new Error("unknown_stage");
  return value;
}
export function stageDefinition(value: string): StageDef {
  return registry.stages[stageId(value)];
}
export function stageWithOutput(output: string): StageId {
  const entry = Object.entries(registry.stages).find(([, s]) => s.outputs.some((o) => o.name === output));
  if (!entry) throw new Error("unknown_output");
  return stageId(entry[0]);
}
export function needsDesign(workflow: string, flags: RequestFlags): boolean {
  return flags.touches_ui && workflow !== "refactor" && !flags.has_approved_baseline;
}
export function resolveStages(
  workflow: string,
  flags: RequestFlags,
  taskKeys: readonly string[],
): ResolvedStep[] {
  if (!isWorkflow(workflow)) throw new Error("unknown_workflow");
  if (workflow === "ui-feature" && !flags.touches_ui) throw new Error("missing_ui_task");
  if (new Set(taskKeys).size !== taskKeys.length) throw new Error("duplicate_task");
  const definition = registry.workflows[workflow];
  function condition(when: Condition): boolean | null {
    switch (when) {
      case "request.touches_ui":
        return flags.touches_ui;
      case "request.touches_backend":
        return flags.touches_backend;
      case "request.needs_design":
        return needsDesign(workflow, flags);
      case "request.needs_system_design":
        return flags.design == null ? null : flags.design !== "none";
      case "request.needs_design_review":
        return flags.design == null
          ? null
          : flags.design === "full" || (flags.design === "delta" && flags.design_large === true);
    }
  }
  function reason(when: Condition, design: boolean): SkipReason {
    if (design && workflow === "refactor") return "refactor_keeps_look";
    if (design && flags.has_approved_baseline) return "approved_baseline";
    switch (when) {
      case "request.touches_ui":
        return "condition_false_ui";
      case "request.touches_backend":
        return "condition_false_backend";
      case "request.needs_design":
        return "condition_false_design";
      case "request.needs_system_design":
        return "condition_false_system_design";
      case "request.needs_design_review":
        return "condition_false_design_review";
    }
  }
  const result: ResolvedStep[] = [];
  function add(
    ids: readonly string[],
    scope?: Scope,
    taskKey: string | null = null,
    when?: Condition,
    design = false,
  ) {
    for (const id of ids) {
      const def = stageDefinition(id);
      const actualScope = scope ?? def.scope;
      const skipped = when !== undefined && condition(when) === false;
      result.push({
        stageId: stageId(id),
        scope: actualScope,
        taskKey,
        skipped,
        reason: skipped && when ? reason(when, design) : null,
      });
    }
  }
  for (const id of definition.planning) {
    const when = definition.planning_when?.[id];
    if (
      (when === "request.needs_system_design" || when === "request.needs_design_review") &&
      flags.design_choice == null
    )
      continue;
    add([id], undefined, null, when);
  }
  for (const id of definition.after_plan ?? []) {
    if (stageDefinition(id).scope === "task") for (const key of taskKeys) add([id], "task", key);
    else add([id]);
  }
  add(definition.design.stages, undefined, null, definition.design.when, true);
  for (const key of taskKeys) add(definition.per_task, "task", key);
  for (const id of definition.final.stages) add([id], "request", null, definition.final.when?.[id]);
  return result;
}

const ACRONYMS = new Set(["pr", "ui", "qa"]);
function words(id: string): string {
  const text = id
    .split(/[_-]/)
    .map((word) => (ACRONYMS.has(word) ? word.toUpperCase() : word))
    .join(" ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}
/** The registry carries Vietnamese labels only; English is derived from the id. */
export function stageLabel(id: string, locale: "en" | "vi"): string {
  return locale === "vi" && isStageId(id) ? registry.stages[id].label : words(id);
}
export function workflowLabel(id: string): string {
  return words(id);
}
