import { githubTokenFixture } from "./github-token";
import type { RepositoryStatus } from "@/generated/contracts";
import type { BootstrapIntent, StudioClient, StudioSnapshot } from "../studio-client";
import type { Storage } from "./storage";
import { repositoryProfiles } from "./repository-state";

/** Project tạo từ intent nằm riêng ở đây: dataset mẫu có danh sách project cố định. */
type Link = {
  intentId: string;
  name: string;
  status: RepositoryStatus | null;
  requestId: string | null;
  baseMoved: boolean;
};
type Data = { links: Record<string, Link>; keys: Record<string, string> };
const storageKey = "aegisflow-bootstrap-links";

type Wrapped =
  | "githubTokenStatus"
  | "saveGitHubToken"
  | "removeGitHubToken"
  | "bootstrapIntent"
  | "bootstrapProject"
  | "bootstrapRepository"
  | "bootstrapScaffold"
  | "listRepositories"
  | "listRepositoryProfiles"
  | "getRepositoryView"
  | "repositoryCommand"
  | "snapshot";
type Base = Pick<
  StudioClient,
  "bootstrapIntent" | "listRepositories" | "listRepositoryProfiles" | "getRepositoryView"
> &
  Pick<
    StudioClient,
    "repositoryCommand" | "snapshot" | "githubTokenStatus" | "saveGitHubToken" | "removeGitHubToken"
  >;

export function bootstrapLinkFixture(storage: Storage, base: Base): Pick<StudioClient, Wrapped> {
  const read = (): Data => {
    const saved = JSON.parse(storage.getItem(storageKey) ?? "null") as Partial<Data> | null;
    return { links: saved?.links ?? {}, keys: saved?.keys ?? {} };
  };
  const write = (data: Data) => storage.setItem(storageKey, JSON.stringify(data));
  const etag = (link: Link) => `"bootstrap:${link.status}"`;
  const repository = (projectId: string, link: Link) =>
    ({
      project_id: projectId,
      repository_id: `repository-${projectId}`,
      status: link.status,
      revision: 1,
    }) as Awaited<ReturnType<StudioClient["getRepository"]>>;
  /** Cùng khóa thì trả lại kết quả cũ, như server. */
  function once<T>(key: string, run: (data: Data) => T): T {
    const data = read();
    if (data.keys[key]) return JSON.parse(data.keys[key]) as T;
    const value = run(data);
    data.keys[key] = JSON.stringify(value);
    write(data);
    return value;
  }
  function linked(data: Data, projectId: string): Link {
    const link = data.links[projectId];
    if (!link) throw new Error("not_bootstrapped");
    return link;
  }
  const tokens = githubTokenFixture((project) => linked(read(), project), storage);
  return {
    githubTokenStatus: (project, ref) =>
      read().links[project] ? tokens.githubTokenStatus(project, ref) : base.githubTokenStatus(project, ref),
    saveGitHubToken: (project, input, key, etag) =>
      read().links[project]
        ? tokens.saveGitHubToken(project, input, key, etag)
        : base.saveGitHubToken(project, input, key, etag),
    removeGitHubToken: (project, ref, revision, key, etag) =>
      read().links[project]
        ? tokens.removeGitHubToken(project, ref, revision, key, etag)
        : base.removeGitHubToken(project, ref, revision, key, etag),
    async bootstrapIntent(id): Promise<BootstrapIntent> {
      const intent = await base.bootstrapIntent(id);
      const found = Object.entries(read().links).find(([, link]) => link.intentId === id);
      if (!found) return { ...intent, projectId: null, requestId: null, baseMatchesSeed: null };
      const [projectId, link] = found;
      const status = link.status;
      return {
        ...intent,
        projectId,
        requestId: link.requestId,
        repository:
          status === null
            ? "none"
            : status === "ready"
              ? "ready"
              : ["registered", "checking", "cloning", "syncing"].includes(status)
                ? "checking"
                : "failed",
        baseMatchesSeed: status === "ready" ? !link.baseMoved : null,
      };
    },
    async bootstrapProject(intentId, input, key) {
      const intent = await base.bootstrapIntent(intentId);
      return once(key, (data) => {
        if (intent.status !== "done") throw new Error("bootstrap_not_done");
        if (Object.values(data.links).some((link) => link.intentId === intentId))
          throw new Error("already_linked");
        const projectId = `bootstrap-${crypto.randomUUID()}`;
        data.links[projectId] = {
          intentId,
          name: input.name,
          status: null,
          requestId: null,
          baseMoved: false,
        };
        return { projectId };
      });
    },
    async bootstrapRepository(projectId, input, key) {
      return once(key, (data) => {
        const link = linked(data, projectId);
        if (![...repositoryProfiles, ...tokens.tokenProfiles(projectId)].includes(input.profileRef))
          throw new Error("profile_unavailable");
        if (link.status) throw new Error("repository_already_bound");
        link.status = "checking";
        return { repositoryId: `repository-${projectId}` };
      });
    },
    async bootstrapScaffold(projectId, key) {
      return once(key, (data) => {
        const link = linked(data, projectId);
        if (link.requestId) throw new Error("already_started");
        if (link.status !== "ready") throw new Error("repository_not_ready");
        if (link.baseMoved) throw new Error("base_moved");
        link.requestId = `request-${crypto.randomUUID()}`;
        return { requestId: link.requestId, key: "REQ-001" };
      });
    },
    async listRepositoryProfiles(projectId) {
      return read().links[projectId]
        ? [...new Set([...repositoryProfiles, ...tokens.tokenProfiles(projectId)])]
        : base.listRepositoryProfiles(projectId);
    },
    async listRepositories(projectId, cursor) {
      const link = read().links[projectId];
      if (!link) return base.listRepositories(projectId, cursor);
      return { items: link.status ? [repository(projectId, link)] : [] };
    },
    async getRepositoryView(projectId, id) {
      const link = read().links[projectId];
      if (!link) return base.getRepositoryView(projectId, id);
      return {
        data: repository(projectId, link),
        etag: etag(link),
        clonePath: null,
        contextStale: false,
        graphifyStale: null,
        activeRequestKeys: [],
      };
    },
    async repositoryCommand(input) {
      const data = read();
      const link = data.links[input.projectId];
      if (!link) return base.repositoryCommand(input);
      if (input.etag !== etag(link)) return { kind: "stale", currentRevision: 1 };
      if (input.action === "clone") link.status = "cloning";
      else if (input.action === "sync") link.status = "syncing";
      else link.status = "checking";
      write(data);
      return { kind: "recorded", value: { repositoryId: input.repositoryId } };
    },
    async snapshot(projectId) {
      const link = read().links[projectId];
      if (!link) return base.snapshot(projectId);
      const requests = link.requestId ? [{ data: { request_id: link.requestId, key: "REQ-001" } }] : [];
      return { projectId, projectName: link.name, requests } as unknown as StudioSnapshot;
    },
  };
}
