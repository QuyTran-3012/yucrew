import { githubTokenFixture } from "./github-token";
import type { RepositoryClient, RepositoryReason, RepositoryResult, StudioSnapshot } from "../studio-client";
import type { FixtureOptions } from "./fixture-client";
import { load, save, STORAGE_KEY } from "./storage";
import {
  normalizeRepositoryUrl,
  reduceRepository,
  validBranch,
  type RepositoryInput,
} from "./repository-rules";
import { profilePermissions, repositoryProfiles } from "./repository-state";
export function createRepositoryClient(
  options: FixtureOptions,
  authorized: (id: string) => boolean,
  blockedByStream: (id: string) => boolean,
  notify: (id: string) => void,
): RepositoryClient {
  const deny = (): Extract<RepositoryResult, { kind: "blocked" }> => ({
    kind: "blocked",
    reasons: ["project_unavailable"],
  });
  const readable = (projectId: string) => {
    if (!authorized(projectId)) throw new Error("project_unavailable");
    if (options.scenario === "error") throw new Error("fixture_error");
    return load(options.storage).data;
  };
  const tokens = githubTokenFixture(readable, options.storage);
  const profiles = (project: string) => [
    ...new Set([...repositoryProfiles, ...tokens.tokenProfiles(project)]),
  ];
  const permissions = (project: string, ref: string) =>
    tokens.tokenPermissions(project, ref) ?? profilePermissions(ref);
  const activeKeys = (snapshot: StudioSnapshot) =>
    snapshot.requests.filter((r) => !["merged", "cancelled"].includes(r.data.status)).map((r) => r.data.key);
  const unavailable = (projectId: string): RepositoryReason | null => {
    if (!options.online() || options.scenario === "offline") return "offline";
    if (!options.locks) return "locks_unavailable";
    if (blockedByStream(projectId)) return "stream_gap";
    if (options.scenario === "stale") return "stale_snapshot";
    return null;
  };
  async function write(action: RepositoryInput): Promise<RepositoryResult> {
    const projectId = action.kind === "complete" ? action.projectId : action.input.projectId;
    if (!authorized(projectId)) return deny();
    if (action.kind === "map" && options.libraryOwner === false)
      return { kind: "blocked", reasons: ["owner_required"] };
    const reason = unavailable(projectId);
    if (reason) return { kind: "blocked", reasons: [reason] };
    return options.locks!.request(STORAGE_KEY, async () => {
      const reason = unavailable(projectId);
      if (reason) return { kind: "blocked", reasons: [reason] };
      const { data } = load(options.storage);
      const project = data.projects.find((p) => p.projectId === projectId);
      if (!project) return deny();
      const reduced = reduceRepository(data.repositories, action, {
        at: options.clock(),
        id: options.id(),
        activeRequestKeys: activeKeys(project),
        profiles: profiles(projectId),
        permissions: (ref) => permissions(projectId, ref),
      });
      if (reduced.next !== data.repositories) {
        data.repositories = reduced.next;
        project.streamSeq++;
        delete project.notice;
        save(options.storage, data);
        notify(projectId);
        if (options.fault?.drop || (options.scenario === "lost-response" && !lost)) {
          lost = true;
          if (options.fault) options.fault.drop = false;
          throw new Error("response_lost");
        }
      }
      return reduced.result;
    });
  }
  let lost = false;
  const view = (projectId: string, id: string) => {
    const data = readable(projectId);
    const repo = data.repositories.repositories.find(
      (r) => r.data.project_id === projectId && r.data.repository_id === id,
    );
    const project = data.projects.find((p) => p.projectId === projectId);
    if (!repo || !project) throw new Error("repository_not_found");
    return {
      ...repo,
      canWrite: (options.libraryOwner ?? true) && (repo.canWrite ?? true),
      clonePath: repo.data.status === "ready" || repo.data.status === "sync_failed" ? repo.clonePath : null,
      activeRequestKeys: activeKeys(project),
    };
  };
  return {
    ...tokens,
    async listRepositories(projectId, cursor) {
      const state = readable(projectId);
      const items =
        options.scenario === "empty"
          ? []
          : state.repositories.repositories
              .filter((r) => r.data.project_id === projectId && (!cursor || r.data.repository_id > cursor))
              .map((r) => r.data)
              .sort((a, b) => a.repository_id.localeCompare(b.repository_id));
      return { items };
    },
    async getRepository(projectId, id) {
      return view(projectId, id).data;
    },
    async getRepositoryView(projectId, id) {
      return view(projectId, id);
    },
    async listRepositoryProfiles(projectId) {
      readable(projectId);
      return profiles(projectId);
    },
    async listRepositoryOperations(projectId, id) {
      view(projectId, id);
      return readable(projectId)
        .repositories.operations.filter((o) => o.data.project_id === projectId && o.data.repository_id === id)
        .map(({ previousStatus, ...o }) => {
          void previousStatus;
          return o;
        });
    },
    async getOperation(projectId, operationId) {
      const item = readable(projectId).repositories.operations.find(
        (o) => o.data.project_id === projectId && o.data.operation_id === operationId,
      );
      if (!item) throw new Error("operation_not_found");
      if (item.data.status === "running" && !unavailable(projectId))
        await write({ kind: "complete", projectId, operationId });
      const operation = readable(projectId).repositories.operations.find(
        (o) => o.data.project_id === projectId && o.data.operation_id === operationId,
      );
      if (!operation) throw new Error("operation_not_found");
      return operation.data;
    },
    async checkRepositoryAccess(input) {
      if (!authorized(input.projectId)) return deny();
      const reason = unavailable(input.projectId);
      if (reason) return { kind: "blocked", reasons: [reason] };
      const url = normalizeRepositoryUrl(input.url);
      if (!url) return { kind: "blocked", reasons: ["invalid_repository_url"] };
      if (!profiles(input.projectId).includes(input.profileRef))
        return { kind: "blocked", reasons: ["profile_unavailable"] };
      if (!validBranch(input.defaultBranch ?? "main"))
        return { kind: "blocked", reasons: ["invalid_branch"] };
      return {
        kind: "recorded",
        value: {
          url,
          profileRef: input.profileRef,
          defaultBranch: input.defaultBranch ?? "main",
          permissions: permissions(input.projectId, input.profileRef),
          checkedAt: options.clock(),
          source: "fixture_profile",
        },
      };
    },
    registerRepository: (input) => write({ kind: "register", input }),
    codeMapCommand: (input) => write({ kind: "map", input }),
    repositoryCommand: (input) => write({ kind: "command", input }),
    updateRepositoryProfile: (input) => write({ kind: "profile", input }),
  };
}
