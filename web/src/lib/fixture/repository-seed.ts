import type { RepositoryState } from "./repository-state";
import { repositoryEtag, profilePermissions } from "./repository-state";
export function repositorySeed(): RepositoryState {
  return {
    repositories: ["fixture-workspace", "fixture-sandbox"].map((projectId, i) => ({
      data: {
        repository_id: `repository-${i + 1}`,
        project_id: projectId,
        revision: 1,
        epoch: 1,
        url: `https://github.com/example/${i ? "agent-kit" : "notes"}`,
        default_branch: "main",
        profile_ref: i ? "github-read" : "github-delivery",
        permission_revision: 1,
        permissions: profilePermissions(i ? "github-read" : "github-delivery"),
        checked_at: "2026-12-23T10:00:00Z",
        check_source: "fixture_profile",
        github_repo_id: i + 1001,
        remote_sha: i ? null : "1234567890abcdef1234567890abcdef12345678",
        status: i ? "clone_failed" : "ready",
        error_code: i ? "clone_failed" : null,
      },
      etag: repositoryEtag(`repository-${i + 1}`, 1),
      clonePath: i ? null : "/worker/clones/example/notes",
      contextStale: false,
      graphifyStale: null,
      activeRequestKeys: [],
    })),
    operations: [],
    receipts: [],
  };
}
