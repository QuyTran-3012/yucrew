"use client";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from "react";
import type { EventSourceLike } from "./api/event-stream";
import { createApiClient } from "./api/api-client";
import { navigate } from "@/features/session/navigate";
import { safePath } from "@/features/session/safe-path";
import type { CommandResult, StudioClient, StudioSnapshot } from "./studio-client";
import { createBrowserFixtureClient, type Scenario } from "./fixture/fixture-client";
export type AsyncState = "loading" | "empty" | "error" | "offline" | "stale" | "ready";
type Project = Awaited<ReturnType<StudioClient["listProjects"]>>[number];
type StudioContextValue = {
  client: StudioClient | null;
  projects: Project[];
  snapshot: StudioSnapshot | null;
  status: AsyncState;
  lastSyncedAt: string | null;
  projectId: string;
  setProject(id: string): void;
  refresh(): Promise<void>;
};
const StudioContext = createContext<StudioContextValue | null>(null);
const projectKey = "aegisflow.project";
function subscribeChoice(callback: () => void) {
  window.addEventListener("storage", callback);
  window.addEventListener("aegisflow-project-change", callback);
  return () => {
    window.removeEventListener("storage", callback);
    window.removeEventListener("aegisflow-project-change", callback);
  };
}
function storedChoice(): string | null {
  try {
    return localStorage.getItem(projectKey);
  } catch {
    return null;
  }
}
function scenarioFromUrl(): Scenario | undefined {
  const value = new URLSearchParams(window.location.search).get("scenario");
  switch (value) {
    case "outside-stack":
    case "loading":
    case "empty":
    case "error":
    case "offline":
    case "stale":
    case "pending":
    case "lost-response":
      return value;
    default:
      return undefined;
  }
}
/** Đứt lâu hơn mức này mới báo dữ liệu có thể cũ; dài hơn tổng các lần thử lại của một lượt đọc (5,5 giây). */
const LOST_MS = 8000;
const RESTART_MS = 5000;

export function StudioProvider({
  children,
  client: supplied,
  initialProjectId,
  scenario,
  source = "fixture",
}: {
  children: ReactNode;
  client?: StudioClient;
  initialProjectId?: string;
  scenario?: Scenario;
  source?: "fixture" | "api";
}) {
  const choice = useSyncExternalStore(subscribeChoice, storedChoice, () => null);
  const [sessionChoice, setSessionChoice] = useState<string | null>(null);
  const [catalog, setCatalog] = useState<{
    client: StudioClient | null;
    projects: Project[];
    failed: boolean;
  }>({ client: null, projects: [], failed: false });
  const [view, setView] = useState<{
    projectId: string;
    snapshot: StudioSnapshot | null;
    status: AsyncState;
    lastSyncedAt: string | null;
  }>({ projectId: initialProjectId ?? "", snapshot: null, status: "loading", lastSyncedAt: null });
  const [catalogAttempt, setCatalogAttempt] = useState(0);
  const clientRef = useRef<StudioClient | null>(null);
  const scenarioRef = useRef<{ value: Scenario | undefined } | null>(null);
  const refreshRef = useRef<() => Promise<void>>(async () => undefined);
  const known = (id: string | null | undefined) => catalog.projects.some((p) => p.projectId === id);
  const projectId = known(sessionChoice)
    ? sessionChoice!
    : known(choice)
      ? choice!
      : known(initialProjectId)
        ? initialProjectId!
        : (catalog.projects[0]?.projectId ?? (catalog.client ? "" : (initialProjectId ?? "")));
  function setProject(id: string) {
    if (!known(id)) return;
    try {
      localStorage.setItem(projectKey, id);
      setSessionChoice(null);
    } catch {
      setSessionChoice(id);
    }
    window.dispatchEvent(new Event("aegisflow-project-change"));
  }
  useEffect(() => {
    let live = true;
    if (!scenarioRef.current)
      scenarioRef.current = {
        value: source === "api" ? undefined : (scenario ?? (supplied ? undefined : scenarioFromUrl())),
      };
    const client =
      supplied ??
      clientRef.current ??
      (source === "api"
        ? createApiClient({
            origin: window.location.origin,
            fetch: window.fetch.bind(window),
            eventSource: (url) => new EventSource(url) as unknown as EventSourceLike,
            online: () => navigator.onLine,
            onSessionEnded: () => {
              setView({ projectId: "", snapshot: null, status: "error", lastSyncedAt: null });
              setCatalog({ client: null, projects: [], failed: true });
              navigate(
                `/login?next=${encodeURIComponent(safePath(window.location.pathname + window.location.search))}`,
              );
            },
          })
        : createBrowserFixtureClient(scenarioRef.current.value));
    clientRef.current = client;
    void client.listProjects().then(
      (projects) => {
        if (live) setCatalog({ client, projects, failed: false });
      },
      () => {
        if (live) setCatalog({ client, projects: [], failed: true });
      },
    );
    return () => {
      live = false;
    };
  }, [scenario, supplied, catalogAttempt, source]);
  useEffect(() => {
    const client = catalog.client;
    if (!client || !catalog.projects.some((p) => p.projectId === projectId)) return;
    let live = true;
    let unsubscribe: (() => void) | null = null;
    let seq = -1;
    let applied = 0;
    let offline = !navigator.onLine;
    let lostTimer: ReturnType<typeof setTimeout> | null = null;
    let restartTimer: ReturnType<typeof setTimeout> | null = null;
    const connected = () => {
      if (lostTimer) clearTimeout(lostTimer);
      lostTimer = null;
    };
    const selectedScenario = scenarioRef.current?.value;
    function status(snapshot: StudioSnapshot): AsyncState {
      if (offline || selectedScenario === "offline") return "offline";
      if (selectedScenario === "stale") return "stale";
      return snapshot.requests.length ? "ready" : "empty";
    }
    async function sync() {
      try {
        if (selectedScenario === "loading") return;
        const started = applied;
        const snapshot = await client!.snapshot(projectId);
        // Câu trả lời đến muộn không được đè trạng thái mới hơn đã hiện trong lúc chờ.
        if (!live || (applied !== started && seq > snapshot.streamSeq)) return;
        applied += 1;
        seq = snapshot.streamSeq;
        connected();
        setView({ projectId, snapshot, status: status(snapshot), lastSyncedAt: new Date().toISOString() });
      } catch {
        connected();
        if (live)
          setView((previous) =>
            previous.projectId === projectId && previous.snapshot
              ? { ...previous, status: offline ? "offline" : "stale" }
              : { projectId, snapshot: null, status: offline ? "offline" : "error", lastSyncedAt: null },
          );
      }
    }
    async function start() {
      await sync();
      if (live && seq < 0 && source === "api") {
        // Lần tải đầu hỏng: tự tải lại, không bắt người dùng bấm.
        if (restartTimer) clearTimeout(restartTimer);
        restartTimer = setTimeout(() => void start(), RESTART_MS);
      }
      if (!live || seq < 0 || unsubscribe) return;
      unsubscribe = client!.subscribe(
        projectId,
        seq,
        (snapshot) => {
          if (!live || (source === "fixture" && snapshot.streamSeq <= seq)) return;
          applied += 1;
          connected();
          const gap = source === "fixture" && snapshot.streamSeq > seq + 1;
          seq = snapshot.streamSeq;
          if (gap) {
            setView((v) => ({ ...v, status: "stale" }));
            void sync();
          } else
            setView({
              projectId,
              snapshot,
              status: status(snapshot),
              lastSyncedAt: new Date().toISOString(),
            });
        },
        () => {
          if (!live) return;
          // Mỗi hộp Docker mở hay đóng làm trình duyệt đứt kết nối một nhịp; nối lại kịp thì không báo.
          lostTimer ??= setTimeout(() => {
            lostTimer = null;
            if (live) setView((v) => ({ ...v, status: "stale" }));
          }, LOST_MS);
          void sync();
        },
      );
    }
    const goOffline = () => {
      offline = true;
      setView((v) => ({ ...v, status: "offline" }));
    };
    const goOnline = () => {
      offline = false;
      void start();
    };
    refreshRef.current = start;
    window.addEventListener("offline", goOffline);
    window.addEventListener("online", goOnline);
    void start();
    return () => {
      live = false;
      connected();
      if (restartTimer) clearTimeout(restartTimer);
      unsubscribe?.();
      window.removeEventListener("offline", goOffline);
      window.removeEventListener("online", goOnline);
    };
  }, [projectId, catalog, source]);
  const catalogFailed = catalog.failed;
  const refresh = useCallback(async () => {
    if (catalogFailed) setCatalogAttempt((n) => n + 1);
    else await refreshRef.current();
  }, [catalogFailed]);
  const current =
    view.projectId === projectId
      ? view
      : { projectId, snapshot: null, status: "loading" as const, lastSyncedAt: null };
  const status = catalog.failed
    ? "error"
    : catalog.client && !catalog.projects.length
      ? "empty"
      : current.status;
  return (
    <StudioContext.Provider
      value={{
        ...current,
        status,
        client: catalog.client,
        projects: catalog.projects,
        projectId,
        setProject,
        refresh,
      }}
    >
      {children}
    </StudioContext.Provider>
  );
}
export function useStudio(): StudioContextValue {
  const value = useContext(StudioContext);
  if (!value) throw new Error("studio_provider_required");
  return value;
}
function stableBody(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(stableBody).join(",")}]`;
  if (value && typeof value === "object")
    return `{${Object.entries(value)
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([k, v]) => `${JSON.stringify(k)}:${stableBody(v)}`)
      .join(",")}}`;
  return JSON.stringify(value) ?? "null";
}
export function useCommandIntent<T extends object, R, Result extends { kind: string } = CommandResult<R>>(
  send: (input: Omit<T, "idempotencyKey"> & { idempotencyKey: string }) => Promise<Result>,
) {
  const intent = useRef<{
    body: string;
    key: string;
    pending: Promise<Result> | null;
    recorded: boolean;
  } | null>(null);
  return useCallback(
    (body: Omit<T, "idempotencyKey">) => {
      const serialized = stableBody(body);
      if (!intent.current || intent.current.body !== serialized || intent.current.recorded)
        intent.current = { body: serialized, key: crypto.randomUUID(), pending: null, recorded: false };
      const current = intent.current;
      if (current.pending) return current.pending;
      const input = { ...body, idempotencyKey: current.key };
      const promise = send(input)
        .then((result) => {
          current.recorded = result.kind === "recorded";
          return result;
        })
        .finally(() => {
          current.pending = null;
        });
      current.pending = promise;
      return promise;
    },
    [send],
  );
}
