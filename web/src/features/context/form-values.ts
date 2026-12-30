import {
  libraryValues,
  libraryChange,
  sameLibrary,
  type LibraryPolicyView,
  type LibraryValues,
} from "./library-values";
import type { AgentRegistry, DraftChanges } from "@/lib/agent-management";

type Stage = AgentRegistry["stages"][number];
export type FormValues = {
  library?: LibraryValues | null;
  prompt: string;
  skills: string[];
  cliOrder: string[];
  modelTier: string;
  tokenLimit: string;
  minutes: string;
};

export function valuesOf(
  stage: Stage,
  changes?: DraftChanges,
  policy?: LibraryPolicyView["policy"],
): FormValues {
  const s = stage.settings;
  return {
    library: libraryValues(policy ?? null, changes?.library?.global),
    prompt: changes?.prompts?.[stage.id] ?? s?.prompt ?? "",
    skills:
      changes?.skills?.[stage.id] ??
      s?.skills.filter((skill) => skill.enabled).map((skill) => skill.id) ??
      [],
    cliOrder: changes?.cli_order?.[stage.role] ?? s?.cliOrder ?? [],
    modelTier: changes?.model_tier?.[stage.role] ?? s?.modelTier ?? "",
    tokenLimit: String(changes?.token_limit?.[stage.id] ?? s?.tokenLimit ?? ""),
    minutes: String(changes?.minutes?.[stage.id] ?? s?.minutes ?? ""),
  };
}
const whole = (value: string) => /^\d+$/.test(value) && Number.isSafeInteger(Number(value));
export function invalidFields(values: FormValues): ("tokenLimit" | "minutes")[] {
  return (["tokenLimit", "minutes"] as const).filter((field) => !whole(values[field]));
}
export function changesOf(
  stage: Stage,
  values: FormValues,
  policy?: LibraryPolicyView["policy"],
): DraftChanges {
  const base = valuesOf(stage, undefined, policy),
    changes: DraftChanges = {};
  if (values.library && !sameLibrary(values.library, base.library))
    return { library: { global: libraryChange(values.library) } };
  if (values.prompt !== base.prompt) changes.prompts = { [stage.id]: values.prompt };
  const a = new Set(values.skills),
    b = new Set(base.skills);
  if (a.size !== b.size || [...a].some((id) => !b.has(id))) changes.skills = { [stage.id]: [...a] };
  if (
    values.cliOrder.join(",") !== base.cliOrder.join(",") &&
    values.cliOrder.every((x) => x === "claude" || x === "codex")
  )
    changes.cli_order = { [stage.role]: values.cliOrder as ("claude" | "codex")[] };
  if (
    values.modelTier !== base.modelTier &&
    (values.modelTier === "strong" || values.modelTier === "cheap" || values.modelTier === "risk")
  )
    changes.model_tier = { [stage.role]: values.modelTier };
  if (whole(values.tokenLimit) && Number(values.tokenLimit) !== stage.settings?.tokenLimit)
    changes.token_limit = { [stage.id]: Number(values.tokenLimit) };
  if (whole(values.minutes) && Number(values.minutes) !== stage.settings?.minutes)
    changes.minutes = { [stage.id]: Number(values.minutes) };
  return changes;
}
