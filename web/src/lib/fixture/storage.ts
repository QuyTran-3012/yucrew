import { repositorySeed } from "./repository-seed";
import { validateRepositoryState } from "./repository-validation";
import type { RepositoryState } from "./repository-state";
import { DATASET_VERSION, projects } from "./dataset";
import { validateSnapshot } from "./validation";
import type { FixtureSnapshot } from "./state";
export const STORAGE_KEY = "aegisflow-studio-fixture";
export type Storage = { getItem(key: string): string | null; setItem(key: string, value: string): void };
export type StoredData = { version: number; projects: FixtureSnapshot[]; repositories: RepositoryState };
function valid(value: unknown): value is StoredData {
  if (
    !value ||
    typeof value !== "object" ||
    !("version" in value) ||
    value.version !== DATASET_VERSION ||
    Object.keys(value).length !== 3 ||
    !("repositories" in value) ||
    !validateRepositoryState(value.repositories) ||
    !("projects" in value)
  )
    return false;
  const candidates = value.projects;
  return (
    Array.isArray(candidates) &&
    candidates.length === projects.length &&
    candidates.every(validateSnapshot) &&
    projects.every((p) => candidates.some((v: FixtureSnapshot) => v.projectId === p.projectId))
  );
}
const cache = new WeakMap<Storage, { raw: string; data: StoredData }>();
export function load(storage: Storage): { data: StoredData; reset: boolean } {
  const raw = storage.getItem(STORAGE_KEY);
  if (raw !== null) {
    const cached = cache.get(storage);
    if (cached?.raw === raw) return { data: structuredClone(cached.data), reset: false };
    try {
      const value: unknown = JSON.parse(raw);
      if (valid(value)) {
        cache.set(storage, { raw, data: structuredClone(value) });
        return { data: value, reset: false };
      }
    } catch {
      /* Invalid persisted data is replaced by the seed. */
    }
  }
  const seeded = structuredClone(projects);
  const waiting = seeded[0]?.requests.find((r) => r.data.key === "REQ-079");
  if (waiting)
    waiting.quotaWait = { cli: "claude", since: null, nextTryAt: "2030-01-01T01:01:00Z", resetAt: null };
  if (raw !== null)
    seeded.forEach((p) => {
      p.notice = "reset";
    });
  return {
    data: { version: DATASET_VERSION, projects: seeded, repositories: repositorySeed() },
    reset: raw !== null,
  };
}
export function save(storage: Storage, data: StoredData) {
  try {
    const raw = JSON.stringify(data);
    storage.setItem(STORAGE_KEY, raw);
    if (valid(data)) cache.set(storage, { raw, data: structuredClone(data) });
  } catch {
    throw new Error("storage_failed");
  }
}
