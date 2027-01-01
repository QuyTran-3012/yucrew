import { reduce } from "./reducer";
import { resolveStages } from "../registry";
import { previewForIntent } from "./bootstrap";
import { createSimulatedRequest } from "./creation";
import { emptySnapshot, publicSnapshot, type FixtureSnapshot } from "./state";
import { githubTokenFixture } from "./github-token";
import type { RepositoryStatus } from "@/generated/contracts";
import type { BootstrapIntent, StudioClient } from "../studio-client";
import type { Storage } from "./storage";
import { repositoryProfiles } from "./repository-state";

/** Project tạo từ intent nằm riêng ở đây: dataset mẫu có danh sách project cố định. */
type Link = {
  intentId: string;
  name: string;
  status: RepositoryStatus | null;
  requestId: string | null;
  baseMoved: boolean;
  snapshot?: FixtureSnapshot;
  preview?: import("../studio-client").BootstrapPreview | null;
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
  | "snapshot"
  | "listProjects"
  | "subscribe"
  | "decide";
type Base = Pick<
  StudioClient,
  "bootstrapIntent" | "listRepositories" | "listRepositoryProfiles" | "getRepositoryView"
> &
  Pick<
    StudioClient,
    | "repositoryCommand"
    | "snapshot"
    | "listProjects"
    | "subscribe"
    | "decide"
    | "githubTokenStatus"
    | "saveGitHubToken"
    | "removeGitHubToken"
  >;

export function bootstrapLinkFixture(
  storage: Storage,
  base: Base,
  owner = true,
): Pick<StudioClient, Wrapped> {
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
  function once<T>(key: string, run: (data: Data) => T, body?: unknown): T {
    const data = read();
    const saved = data.keys[key];
    if (saved) {
      const receipt = JSON.parse(saved) as { body?: string; value?: T };
      if (body !== undefined) {
        if (receipt.body !== JSON.stringify(body)) throw new Error("idempotency_conflict");
        return receipt.value as T;
      }
      return receipt as T;
    }
    const value = run(data);
    data.keys[key] = JSON.stringify(body === undefined ? value : { body: JSON.stringify(body), value });
    write(data);
    return value;
  }
  function linked(data: Data, projectId: string): Link {
    if (!owner) throw new Error("project_unavailable");
    const link = data.links[projectId];
    if (!link) throw new Error("not_bootstrapped");
    return link;
  }
  const subscriptions = new Map<string, Set<(snapshot: import("../studio-client").StudioSnapshot) => void>>();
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
      if (!owner) throw new Error("not_found");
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
      if (!owner) throw new Error("owner_required");
      const intent = await base.bootstrapIntent(intentId);
      const preview = await previewForIntent(storage, intentId);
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
          preview,
        };
        return { projectId };
      });
    },
    async bootstrapRepository(projectId, input, key) {
      if (!owner) throw new Error("project_unavailable");
      return once(key, (data) => {
        const link = linked(data, projectId);
        if (![...repositoryProfiles, ...tokens.tokenProfiles(projectId)].includes(input.profileRef))
          throw new Error("profile_unavailable");
        if (link.status) throw new Error("repository_already_bound");
        link.status = "checking";
        return { repositoryId: `repository-${projectId}` };
      });
    },
    async bootstrapScaffold(projectId, input, key) {
      if (!owner) throw new Error("project_unavailable");
      const designChoice = input.designChoice === undefined ? "skip" : input.designChoice;
      if (
        Object.keys(input).some((name) => name !== "designChoice") ||
        !["auto", "always", "skip"].includes(designChoice)
      )
        throw new Error("invalid_request");
      return once(
        `scaffold:${projectId}:${key}`,
        (data) => {
          const link = linked(data, projectId);
          if (link.requestId) throw new Error("already_started");
          if (link.status !== "ready") throw new Error("repository_not_ready");
          if (link.baseMoved) throw new Error("base_moved");
          const snapshot = emptySnapshot(projectId);
          snapshot.projectName = link.name;
          snapshot.repositoryHasCode = false;
          if (link.preview) snapshot.scaffoldPreview = link.preview;
          const request = createSimulatedRequest(
            snapshot,
            {
              title: `Scaffold: ${link.name.trim()}`,
              workflow: designChoice === "skip" ? "scaffold" : "scaffold-design",
              designChoice: designChoice === "skip" ? "auto" : designChoice,
              touchesUi: false,
              touchesBackend: false,
            },
            { id: crypto.randomUUID(), at: new Date().toISOString(), actor: "owner" },
            undefined,
            1,
          );
          if (request.workflow === "scaffold") {
            request.flags.design = null;
            request.flags.design_large = null;
            request.steps = resolveStages(
              request.workflow,
              request.flags,
              request.plans.at(-1)!.data.tasks.map((task) => task.key),
            );
          }
          link.requestId = request.data.request_id;
          link.snapshot = snapshot;
          return { requestId: link.requestId, key: request.data.key };
        },
        { designChoice },
      );
    },
    async listRepositoryProfiles(projectId) {
      if (read().links[projectId] && !owner) throw new Error("project_unavailable");
      return read().links[projectId]
        ? [...new Set([...repositoryProfiles, ...tokens.tokenProfiles(projectId)])]
        : base.listRepositoryProfiles(projectId);
    },
    async listRepositories(projectId, cursor) {
      const link = read().links[projectId];
      if (link && !owner) throw new Error("project_unavailable");
      if (!link) return base.listRepositories(projectId, cursor);
      return { items: link.status ? [repository(projectId, link)] : [] };
    },
    async getRepositoryView(projectId, id) {
      const link = read().links[projectId];
      if (link && !owner) throw new Error("project_unavailable");
      if (!link) return base.getRepositoryView(projectId, id);
      return {
        data: repository(projectId, link),
        etag: etag(link),
        clonePath: null,
        contextStale: false,
        canWrite: true,
        codeMap: {
          state: "none",
          commit: null,
          age: null,
          builtAt: null,
          behind: false,
          codeFiles: null,
          filesLeftOut: null,
          errorCode: null,
        },
        activeRequestKeys: [],
      };
    },
    async repositoryCommand(input) {
      const data = read();
      const link = data.links[input.projectId];
      if (link && !owner) throw new Error("project_unavailable");
      if (!link) return base.repositoryCommand(input);
      if (input.etag !== etag(link)) return { kind: "stale", currentRevision: 1 };
      if (input.action === "clone") link.status = "cloning";
      else if (input.action === "sync") link.status = "syncing";
      else link.status = "checking";
      write(data);
      return { kind: "recorded", value: { repositoryId: input.repositoryId } };
    },
    subscribe(projectId, after, onChange, onStale) {
      if (read().links[projectId] && !owner) throw new Error("project_unavailable");
      if (!read().links[projectId]) return base.subscribe(projectId, after, onChange, onStale);
      const callbacks = subscriptions.get(projectId) ?? new Set();
      callbacks.add(onChange);
      subscriptions.set(projectId, callbacks);
      return () => {
        callbacks.delete(onChange);
        if (!callbacks.size) subscriptions.delete(projectId);
      };
    },
    async decide(input) {
      const data = read();
      const link = data.links[input.projectId];
      if (link && !owner) throw new Error("project_unavailable");
      if (!link) return base.decide(input);
      if (!link.snapshot) throw new Error("not_found");
      const { next, result } = reduce(link.snapshot, {
        operation: "decide",
        input,
        id: crypto.randomUUID(),
        at: new Date().toISOString(),
        actor: "owner",
      });
      link.snapshot = next;
      write(data);
      subscriptions.get(input.projectId)?.forEach((callback) => callback(publicSnapshot(next)));
      return result;
    },
    async listProjects() {
      return [
        ...(await base.listProjects()),
        ...(owner
          ? Object.entries(read().links).map(([projectId, link]) => ({ projectId, name: link.name }))
          : []),
      ];
    },
    async snapshot(projectId) {
      const link = read().links[projectId];
      if (link && !owner) throw new Error("project_unavailable");
      if (!link) return base.snapshot(projectId);
      const snapshot = link.snapshot ?? emptySnapshot(projectId);
      snapshot.projectName = link.name;
      snapshot.repositoryHasCode = false;
      return publicSnapshot(snapshot);
    },
  };
}
