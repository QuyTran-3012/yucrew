import type { components } from "@/generated/api";
export type SkillsResult =
  { kind: "done"; value: components["schemas"]["SkillPageView"] } | { kind: "not_found" | "not_allowed" };
export interface SkillsClient {
  skills(projectId: string | null): Promise<SkillsResult>;
}
