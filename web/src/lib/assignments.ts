import type { components } from "@/generated/api";
import type { AccountResult } from "./accounts";

type Schema = components["schemas"];
export type AssignmentRow = Schema["AssignmentRow"];
export type AssignmentChoice = Schema["AssignmentChoice"];
export type AssignmentNow = Schema["AssignmentNow"];
export type AssignmentOption = Schema["AssignmentOption"];
export type AssignmentLevel = AssignmentRow["level"];
export type AutomaticModel = Schema["AutomaticModel"];
export type AssignmentsView = Schema["AssignmentsView"] & { etag: string };
export interface AssignmentsClient {
  assignments(): Promise<AssignmentsView>;
  /** Danh sách rỗng là về tự động (hoặc về theo vai trò, với một stage). */
  setAssignment(
    input: Pick<AssignmentRow, "scope" | "item" | "level" | "revision" | "etag"> & {
      choices: { accountId: string; model: string; effort?: "low" | "medium" | "high" | null }[];
    },
    key: string,
  ): Promise<AccountResult<{ revision: number }>>;
  setAutomaticModel(
    input: Pick<AutomaticModel, "cli" | "tier" | "model" | "revision" | "etag">,
    key: string,
  ): Promise<AccountResult<{ revision: number }>>;
  resetAssignments(
    input: Schema["AssignmentResetBody"] & { etag: string },
    key: string,
  ): Promise<AccountResult<{ removed: number }>>;
}
