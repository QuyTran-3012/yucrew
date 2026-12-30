import type { GitHubTokenClient, GitHubTokenStatus } from "../github-token";
import type { Storage } from "./storage";

type Permissions = { can_read: boolean; can_push: boolean; can_open_pr: boolean };
type Entry = { status: GitHubTokenStatus; permissions: Permissions };
type Draft = { id: string; revision: number; state: "pending" };
type Data = { profiles: Record<string, Record<string, Entry>>; receipts: Record<string, Draft> };
const storageKey = "aegisflow-github-token-fixture";
export function githubTokenFixture(
  check: (project: string) => unknown,
  storage: Storage,
): GitHubTokenClient & {
  tokenProfiles(project: string): string[];
  tokenPermissions(project: string, ref: string): Permissions | null;
} {
  function read(): Data {
    try {
      return JSON.parse(storage.getItem(storageKey) ?? "null") ?? { profiles: {}, receipts: {} };
    } catch {
      return { profiles: {}, receipts: {} };
    }
  }
  const write = (data: Data) => storage.setItem(storageKey, JSON.stringify(data));
  const status = (data: Data, project: string, ref: string): GitHubTokenStatus =>
    data.profiles[project]?.[ref]?.status ?? {
      profileRef: ref,
      stored: false,
      storedAt: null,
      checkedAt: null,
      result: null,
      revision: 1,
      etag: `"${ref}:1"`,
      simulated: true,
      draftId: null,
      state: null,
    };
  return {
    tokenProfiles: (project) => Object.keys(read().profiles[project] ?? {}),
    tokenPermissions(project, ref) {
      const entry = read().profiles[project]?.[ref];
      return entry
        ? entry.status.stored
          ? entry.permissions
          : { can_read: false, can_push: false, can_open_pr: false }
        : null;
    },
    async githubTokenStatus(project, ref) {
      check(project);
      return status(read(), project, ref);
    },
    async saveGitHubToken(project, input, key, etag) {
      check(project);
      const data = read();
      const receiptKey = JSON.stringify([project, "save", key]);
      if (data.receipts[receiptKey]) return data.receipts[receiptKey];
      if (
        !/^(?:github_pat_|ghs_)[!-~]+$/.test(input.token) ||
        input.token.length < 20 ||
        input.token.length > 500
      )
        throw Error("invalid_token");
      const old = status(data, project, input.profileRef);
      if (
        data.profiles[project]?.[input.profileRef] &&
        (etag !== old.etag || input.revision !== old.revision)
      )
        throw Error("stale");
      const revision = old.revision + 1;
      const value: Draft = { id: crypto.randomUUID(), revision: 1, state: "pending" };
      data.profiles[project] ??= {};
      data.profiles[project][input.profileRef] = {
        permissions: { can_read: input.canRead, can_push: input.canPush, can_open_pr: input.canOpenPr },
        status: {
          ...old,
          revision,
          etag: `"${input.profileRef}:${revision}"`,
          stored: true,
          storedAt: new Date().toISOString(),
          checkedAt: new Date().toISOString(),
          result: "simulated",
          state: "saved",
          draftId: value.id,
        },
      };
      data.receipts[receiptKey] = value;
      write(data);
      return value;
    },
    async removeGitHubToken(project, ref, revision, key, etag) {
      check(project);
      const data = read();
      const receiptKey = JSON.stringify([project, "remove", key]);
      if (data.receipts[receiptKey]) return data.receipts[receiptKey];
      const old = status(data, project, ref);
      if (etag !== old.etag || revision !== old.revision) throw Error("stale");
      const value: Draft = { id: crypto.randomUUID(), revision: 1, state: "pending" };
      data.profiles[project][ref].status = {
        ...old,
        stored: false,
        storedAt: null,
        result: "removed",
        revision: revision + 1,
        etag: `"${ref}:${revision + 1}"`,
        draftId: value.id,
      };
      data.receipts[receiptKey] = value;
      write(data);
      return value;
    },
  };
}
