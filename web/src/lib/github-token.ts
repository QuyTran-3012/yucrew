import type { components } from "@/generated/api";

export type GitHubTokenStatus = components["schemas"]["GitHubTokenStatus"];
export type GitHubTokenInput = components["schemas"]["GitHubTokenBody"];
export type GitHubTokenDraft = components["schemas"]["GitHubTokenDraft"];
export interface GitHubTokenClient {
  githubTokenStatus(projectId: string, profileRef: string): Promise<GitHubTokenStatus>;
  saveGitHubToken(
    projectId: string,
    input: GitHubTokenInput,
    key: string,
    etag?: string,
  ): Promise<GitHubTokenDraft>;
  removeGitHubToken(
    projectId: string,
    profileRef: string,
    revision: number,
    key: string,
    etag: string,
  ): Promise<GitHubTokenDraft>;
}
