import { createFixtureClient, type Scenario, type Lock } from "./fixture-client";
import { STORAGE_KEY, load, save } from "./storage";
import { PROJECT_IDS } from "./dataset";
export function createHarness(
  config: {
    locks?: boolean;
    scenario?: Scenario;
    allProjects?: boolean;
    libraryOwner?: boolean;
    libraryUnavailable?: boolean;
    agentVersionState?: import("../studio-client").Portfolio["agentVersionState"];
  } = {},
) {
  let raw: string | null = null;
  const extra = new Map<string, string>();
  let offline = false;
  let quota = false;
  let id = 0;
  let queue = Promise.resolve();
  const listeners = new Set<(key: string | null) => void>();
  const storage = {
    getItem: (key: string) => (key === STORAGE_KEY ? raw : (extra.get(key) ?? null)),
    setItem: (key: string, value: string) => {
      if (quota) throw new Error("quota");
      if (key !== STORAGE_KEY) {
        extra.set(key, value);
        return;
      }
      raw = value;
      listeners.forEach((fn) => fn(STORAGE_KEY));
    },
  };
  const locks: Lock = {
    async request<T>(_name: string, callback: () => Promise<T>): Promise<T> {
      const result = queue.then(callback);
      queue = result.then(
        () => undefined,
        () => undefined,
      );
      return result;
    },
  };
  const fault = { drop: false, pending: false };
  function tab(libraryOwner = config.libraryOwner) {
    return createFixtureClient({
      storage,
      locks: config.locks === false ? null : locks,
      clock: () => "2026-12-23T08:00:00Z",
      id: () => `test-${++id}`,
      online: () => !offline,
      readableProjects: config.allProjects ? PROJECT_IDS : [PROJECT_IDS[0]],
      scenario: config.scenario,
      libraryOwner,
      libraryUnavailable: config.libraryUnavailable,
      agentVersionState: config.agentVersionState,
      fault,
      onStorage(listener) {
        listeners.add(listener);
        return () => {
          listeners.delete(listener);
        };
      },
    });
  }
  return {
    currentSequence: () => load(storage).data.projects[0].streamSeq,
    listenerCount: () => listeners.size,
    client: tab(),
    projectId: PROJECT_IDS[0],
    foreignProjectId: PROJECT_IDS[1],
    secondTab: () => tab(),
    async nonOwner() {
      return tab(false);
    },
    async prepareLibrary() {
      /* Dữ liệu mẫu đã có sẵn. */
    },
    dropNextResponse() {
      fault.drop = true;
    },
    holdPending() {
      fault.pending = true;
    },
    setRaw(value: string) {
      raw = value;
    },
    setOffline(value: boolean) {
      offline = value;
    },
    failStorage() {
      quota = true;
    },
    async emitOlderStorage() {
      const { data } = load(storage);
      data.projects[0].streamSeq -= 1;
      save(storage, data);
    },
    async createStreamGap() {
      const { data } = load(storage);
      data.projects[0].streamSeq += 2;
      save(storage, data);
    },
  };
}
