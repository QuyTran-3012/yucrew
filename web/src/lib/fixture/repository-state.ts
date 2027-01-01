import type { RepositoryStatus } from "@/generated/contracts";
import type { RepositoryOperationView, RepositoryResult, RepositoryView } from "../studio-client";
export type RepositoryReceipt = { projectId: string; key: string; body: string; result: RepositoryResult };
export type RepositoryState = {
  currentStatePaths?: Record<string, string[]>;
  repositories: RepositoryView[];
  operations: (RepositoryOperationView & { previousStatus: RepositoryStatus })[];
  receipts: RepositoryReceipt[];
};
export const repositoryProfiles = ["github-read", "github-delivery", "github-denied"];
export function profilePermissions(profile: string) {
  return {
    can_read: profile === "github-read" || profile === "github-delivery",
    can_push: profile === "github-delivery",
    can_open_pr: profile === "github-delivery",
  };
}
export function repositoryEtag(id: string, revision: number) {
  return `"repository:${id}:${revision}"`;
}
