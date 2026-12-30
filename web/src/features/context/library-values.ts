import type { components } from "@/generated/api";
import type { DraftChanges } from "@/lib/agent-management";
export type LibraryPolicyView = components["schemas"]["LibraryPolicyView"];
export type LibraryChange = NonNullable<DraftChanges["library"]>[string];
export type LibraryStage = components["schemas"]["LibraryStagePolicy"];
export const bounds = { foundation_tokens: 1200, stack_tokens: 3000, total_tokens: 10000 } as const;
export type Limit = keyof typeof bounds;
export type LibraryValues = {
  digest: string;
  cases: string[];
  stages: { stageId: string; limits: Record<Limit, string> }[];
};
export function libraryValues(
  policy: LibraryPolicyView["policy"],
  change?: LibraryChange,
): LibraryValues | null {
  if (!policy && !change) return null;
  return {
    digest: change?.library_digest ?? policy!.library_digest,
    cases: change?.cases_stacks ?? policy?.cases_stacks ?? [],
    stages: (change ? change.stages : (policy?.stages ?? [])).map((s) => ({
      stageId: s.stage_id,
      limits: Object.fromEntries(Object.keys(bounds).map((k) => [k, String(s[k as Limit])])) as Record<
        Limit,
        string
      >,
    })),
  };
}
export function libraryChange(values: LibraryValues): LibraryChange {
  return {
    library_digest: values.digest,
    cases_stacks: values.cases,
    stages: values.stages
      .filter((s) => Object.entries(bounds).some(([k, v]) => Number(s.limits[k as Limit]) !== v))
      .map(
        (s) =>
          ({
            stage_id: s.stageId,
            ...Object.fromEntries(Object.entries(s.limits).map(([k, v]) => [k, Number(v)])),
          }) as LibraryChange["stages"][number],
      ),
  };
}
export const validLimit = (value: string, max: number) =>
  /^\d+$/.test(value) && Number.isSafeInteger(Number(value)) && Number(value) <= max;
export const validLibrary = (value?: LibraryValues | null) =>
  !value ||
  value.stages.every((s) => Object.entries(bounds).every(([k, v]) => validLimit(s.limits[k as Limit], v)));
export const sameLibrary = (a?: LibraryValues | null, b?: LibraryValues | null) =>
  JSON.stringify(a ? libraryChange(a) : null) === JSON.stringify(b ? libraryChange(b) : null);
