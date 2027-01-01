"use client";
import { useEffect, useRef, useState } from "react";
import { useStudio } from "@/lib/studio-provider";
import type { BootstrapIntent, BootstrapScaffoldInput, StudioClient } from "@/lib/studio-client";

type Repository = Awaited<ReturnType<StudioClient["getRepository"]>>;
export type PathState = {
  intent: BootstrapIntent;
  repository: Repository | null;
  profiles: string[];
  requestKey: string | null;
};
export type Action =
  | { kind: "project"; name: string }
  | { kind: "connect"; profileRef: string }
  | { kind: "repository"; action: "clone" | "check-access" | "sync" | "enable" }
  | { kind: "scaffold"; input: BootstrapScaffoldInput };

const RUNNING = ["checking", "cloning", "syncing"];

async function load(client: StudioClient, id: string): Promise<PathState> {
  const intent = await client.bootstrapIntent(id);
  const state: PathState = { intent, repository: null, profiles: [], requestKey: null };
  const project = intent.projectId;
  if (!project) return state;
  if (intent.requestId) {
    const snapshot = await client.snapshot(project);
    const found = snapshot.requests.find((r) => r.data.request_id === intent.requestId);
    state.requestKey = found?.data.key ?? null;
  } else if (intent.repository === "none") {
    state.profiles = await client.listRepositoryProfiles(project);
  } else if (intent.repository !== "ready") {
    state.repository = (await client.listRepositories(project)).items[0] ?? null;
  }
  return state;
}

/** Còn việc máy chủ tự làm hay không; hết thì ngừng hỏi, chờ chủ sở hữu. */
function moving({ intent, repository }: PathState): boolean {
  if (intent.status === "stopped") return false;
  if (intent.status !== "done") return true;
  if (intent.requestId || intent.repository === "none" || intent.repository === "ready") return false;
  return !!repository && RUNNING.includes(repository.status);
}

export function useBootstrapPath(id: string) {
  const { client } = useStudio();
  const [data, setData] = useState<PathState | null>(null);
  const [error, setError] = useState<"refresh" | "missing" | null>(null);
  const [refused, setRefused] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [round, setRound] = useState(0);
  const [moved, setMoved] = useState(0);
  const sending = useRef(false);
  const focusNext = useRef(false);
  const keys = useRef(new Map<string, string>());

  useEffect(() => {
    if (!client) return;
    let alive = true;
    let finished = false;
    let delay = 3000;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
      if (document.visibilityState !== "visible" || finished) return;
      try {
        const result = await load(client, id);
        if (!alive) return;
        setData(result);
        setError(null);
        if (focusNext.current) {
          focusNext.current = false;
          setMoved((n) => n + 1);
        }
        delay = 3000;
        finished = !moving(result);
      } catch (e) {
        if (!alive) return;
        if (e instanceof Error && e.message === "not_found") {
          setError("missing");
          finished = true;
        } else {
          setError("refresh");
          delay = Math.min(delay * 2, 30000);
        }
      }
      if (timer) clearTimeout(timer);
      if (!finished) timer = setTimeout(poll, delay);
    };
    const visible = () => {
      if (timer) clearTimeout(timer);
      if (document.visibilityState === "visible" && !finished) void poll();
    };
    void poll();
    document.addEventListener("visibilitychange", visible);
    return () => {
      alive = false;
      if (timer) clearTimeout(timer);
      document.removeEventListener("visibilitychange", visible);
    };
  }, [client, id, round]);

  async function send(action: Action, key: string): Promise<void> {
    const project = data!.intent.projectId!;
    if (action.kind === "project") await client!.bootstrapProject(id, { name: action.name }, key);
    else if (action.kind === "connect")
      await client!.bootstrapRepository(project, { profileRef: action.profileRef }, key);
    else if (action.kind === "scaffold") await client!.bootstrapScaffold(project, action.input, key);
    else {
      const repositoryId = data!.repository!.repository_id;
      const view = await client!.getRepositoryView(project, repositoryId);
      const result = await client!.repositoryCommand({
        projectId: project,
        repositoryId,
        action: action.action,
        revision: view.data.revision,
        etag: view.etag,
        idempotencyKey: key,
      });
      if (result.kind === "blocked") throw new Error(result.reasons[0]);
      if (result.kind === "conflict") throw new Error(result.code);
    }
  }

  async function run(action: Action) {
    if (!client || !data || sending.current) return;
    sending.current = true;
    setBusy(true);
    setRefused(null);
    // Cùng thao tác, cùng nội dung thì cùng khóa cho tới khi máy chủ trả lời.
    const body = JSON.stringify(action);
    const key = keys.current.get(body) ?? crypto.randomUUID();
    keys.current.set(body, key);
    try {
      await send(action, key);
      keys.current.delete(body);
      focusNext.current = true;
      setRound((n) => n + 1);
    } catch (e) {
      const code = e instanceof Error ? e.message : "unknown";
      setRefused(code);
      if (code !== "response_lost") {
        keys.current.delete(body);
        setRound((n) => n + 1);
      }
    } finally {
      sending.current = false;
      setBusy(false);
    }
  }

  const refresh = () => {
    setRefused(null);
    setRound((n) => n + 1);
  };
  return { data, error, refused, busy, moved, run, refresh };
}
